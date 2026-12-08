"""Orchestrator runs (supervisor / sequential / parallel).

An Orchestrator runs its members three ways, and all three are real:

- supervisor: the supervisor agent delegates with ``delegate_to_<member>``
  tool calls and synthesizes, exactly the Phase 5 team loop. This
  strategy reuses ``supervisor_service.run_team`` verbatim, with the
  orchestrator id passed through so the parent and child rows are
  tagged ``orchestrator_id`` instead of ``team_id``. No second run loop.
- sequential: members run in list order, each on the original request
  plus the previous member's output (capped at 4000 chars, the same
  cap as the supervisor's worker-result cap).
- parallel: all members run at once on the same input, then the
  results are combined, by a supervisor synthesis when one is set, or
  joined under member headings when there is none.

The rules that hold in all three strategies, same as teams:

- a failing member fails its task, not the whole run: one retry on a
  genuine failure, then the failure is recorded and the run goes on.
  A member that failed because every provider was down, or because a
  guardrail stopped it, is not retried: a second attempt would fail
  the same way, and the run would delegate every member twice. The
  run only fails if every member fails.
- each member run is a first-class run in the trace store, linked by
  ``parent_run_id`` on the child and ``child_run_ids`` on the parent,
  with per-child tokens and cost. One parent telemetry event plus one
  event per member run, so Telemetry totals equal the trace
  ``total_usage``.
- a member gets its task plus context, never another member's full
  transcript: sequential members get the original request plus the
  previous output only.
"""

import asyncio
import logging
import time

from app.core.db import AnyDB, now_iso
from app.services import (
    agent_runtime,
    agent_service,
    guardrails,
    run_store,
    supervisor_service,
)
from app.services.guardrails import BudgetExceededError, InputBlockedError

logger = logging.getLogger(__name__)

# What the next sequential member sees of the previous output, same
# cap as the supervisor's worker-result cap.
PREVIOUS_OUTPUT_CHARS = 4000

# One lock per parent run id, guarding the child-run link step.
# Parallel members all link through _link_child_run: the lock
# serializes the re-read, append and save, so a member can never
# overwrite another member's child id with a stale copy of the list.
# Entries are dropped when the run finishes (see run_orchestrator).
_child_link_locks: dict[str, asyncio.Lock] = {}


def _child_link_lock(run_id: str) -> asyncio.Lock:
    """The lock guarding child-run links for one parent run."""
    lock = _child_link_locks.get(run_id)
    if lock is None:
        lock = asyncio.Lock()
        _child_link_locks[run_id] = lock
    return lock


async def _link_child_run(
    db: AnyDB, run: dict, orchestrator: dict, child_row: dict
) -> None:
    """Link a finished child run to its parent, race-free.

    Tags the child row with the parent and orchestrator, then appends
    the child id to the parent's ``child_run_ids`` and refreshes the
    child totals. The append runs under the per-run lock and re-reads
    the stored parent row first: ids linked by any other writer (or
    an older copy of the row) are merged in instead of overwritten,
    so concurrent members can never lose each other's child ids.
    """
    child_id = str(child_row["id"])
    child_row["parent_run_id"] = str(run["id"])
    child_row["orchestrator_id"] = str(orchestrator["id"])
    child_row["team_id"] = None
    run_store.save_run(db, child_row)
    async with _child_link_lock(str(run["id"])):
        fresh = await run_store.get_run(db, str(run["id"]))
        merged = list(run.get("child_run_ids") or [])
        if fresh is not None:
            for stored_id in fresh.get("child_run_ids") or []:
                if stored_id not in merged:
                    merged.append(stored_id)
        if child_id not in merged:
            merged.append(child_id)
        run["child_run_ids"] = merged
        # Child totals are recomputed from the children's ledger rows,
        # never accumulated from child row fields.
        run_store.refresh_child_usage(db, run)


class OrchestratorRunError(Exception):
    """An orchestrator run failed for a reason the caller should report."""


def _child_summary(result: dict) -> dict:
    usage = result.get("usage") or {}
    return {
        "run_id": result.get("run_id"),
        "agent_id": result.get("agent_id") or "",
        "agent_name": result.get("agent_name") or "",
        "status": result.get("status"),
        "output": result.get("output"),
        "error": result.get("error"),
        "usage": {
            "prompt_tokens": usage.get("prompt_tokens") or 0,
            "completion_tokens": usage.get("completion_tokens") or 0,
            "total_tokens": usage.get("total_tokens") or 0,
            "cost_usd": usage.get("cost_usd") or 0.0,
        },
    }


async def _load_orchestrator_agents(
    db: AnyDB, orchestrator: dict
) -> tuple[dict | None, list[dict]]:
    """Load the supervisor (when set) and member agents fresh.

    Fail fast on a missing one. Member names and delegate tool names
    are re-derived from the live agent at every run, not read from the
    stored row: if an agent is renamed, the run follows the new name
    with no orchestrator edit. The stored row keeps its names as a
    fallback for display only.
    """
    from app.services.agent_team_service import delegate_tool_name

    supervisor = None
    supervisor_id = orchestrator.get("supervisor_agent_id")
    if supervisor_id:
        supervisor = await agent_service.get_agent_by_id(db, str(supervisor_id))
        if supervisor is None or supervisor.get("deleted_at"):
            raise OrchestratorRunError("supervisor agent not found or deleted")
    taken: set[str] = set()
    members: list[dict] = []
    for member in sorted(orchestrator.get("members") or [], key=lambda m: m.get("order", 0)):
        agent = await agent_service.get_agent_by_id(db, str(member["agent_id"]))
        if agent is None or agent.get("deleted_at"):
            raise OrchestratorRunError(
                f"member agent '{member.get('agent_name') or member.get('agent_id')}' not found or deleted"
            )
        members.append({
            **member,
            "agent_name": agent.get("name") or member.get("agent_name"),
            "tool_name": delegate_tool_name(agent.get("name") or "member", taken),
            "agent": agent,
        })
    if not members:
        raise OrchestratorRunError("orchestrator has no members")
    return supervisor, members


async def _run_member(
    db: AnyDB,
    run: dict,
    orchestrator: dict,
    member: dict,
    member_input: str,
    user_id: str | None,
    budget_overrides: dict | None,
    trigger_source: str | None,
) -> dict:
    """Run one member once and link it as a child run.

    Returns the child summary (with ``role`` and the member input for
    the caller to record). The child row is already persisted and
    linked; the parent totals are updated here so the caller never
    has to remember to.
    """
    started = time.monotonic()
    result = await agent_runtime.run_agent(
        db, member["agent"], member_input,
        session_id=str(run["session_id"]),
        user_id=user_id, store_memory=False,
        budget_overrides=budget_overrides,
        trigger_source=trigger_source,
    )
    child_id = result.get("run_id")
    child_row = await run_store.get_run(db, str(child_id)) if child_id else None
    if child_row is not None:
        await _link_child_run(db, run, orchestrator, child_row)
    summary = _child_summary({
        **result,
        "agent_id": member["agent_id"],
        "agent_name": member["agent_name"],
    })
    summary["role"] = member["role"]
    ok = result.get("status") == "completed"
    await run_store.add_step(db, run, {
        "kind": "handoff",
        "name": f"run {member['agent_name']}",
        "status": "completed" if ok else "failed",
        "tool_name": member["tool_name"],
        "tool_args": {"task": member_input[:500]},
        "input": member_input,
        "output": (
            (result.get("output") or "")[:PREVIOUS_OUTPUT_CHARS]
            if ok else (result.get("error") or "sub-agent run failed")
        ),
        "duration_ms": int((time.monotonic() - started) * 1000),
        "error_message": None if ok else str(result.get("error") or "sub-agent run failed"),
    })
    return summary


async def _parent_cancel_requested(db: AnyDB, run: dict) -> bool:
    """True when the parent run was cancelled while members run.

    The cancel endpoint only flags a running sequential/parallel
    parent (no loop owns it to finish it), so the member loops check
    the flag between members and stop instead of running on.
    """
    fresh = await run_store.get_run(db, str(run["id"]))
    if fresh is None:
        return False
    return bool(fresh.get("cancel_requested")) or fresh.get("status") == "cancelled"


def _retryable_failure(summary: dict) -> bool:
    """True when a failed member is worth one retry.

    A provider outage is not a member failure: the member never got
    to attempt its task, and an immediate retry hits the same dead
    gateway. Same for a guardrail stop: the budget is spent, or the
    input is blocked, and the retry would hit the same wall with the
    same input (the guardrail contract is "the caller reports it,
    never retries"). Retrying those doubled every delegation in a
    run during the AgentRouter outage: 7 members, 14 handoffs, all
    failing the same way. Only a genuine member failure, one a
    second attempt might clear, is retried.
    """
    error = summary.get("error") or ""
    if agent_runtime._is_all_providers_error(error):
        return False
    if error.startswith("Input blocked by the input guardrail"):
        return False
    if "would be exceeded by the next model call" in error:
        return False
    if error.startswith("run hit the max "):
        return False
    return True


async def _run_member_with_retry(
    db: AnyDB,
    run: dict,
    orchestrator: dict,
    member: dict,
    member_input: str,
    user_id: str | None,
    budget_overrides: dict | None,
    trigger_source: str | None,
    max_retries: int,
) -> tuple[list[dict], int]:
    """Run a member, retrying on failure.

    Returns (summaries, attempts): one summary per attempt, so the
    envelope's child_runs lists every child run the trace holds and
    total_usage always equals the trace totals. Only a genuinely
    failed member is retried: a provider outage or guardrail stop is
    recorded as-is, never retried, so a run never delegates a member
    twice for a failure a second attempt cannot fix. A parked member
    (paused or awaiting_approval) is never retried with a fresh run:
    the parked run stays the one to continue, and a fresh run would
    orphan it. A cancelled member is not retried either: something
    cancelled it on purpose, and a fresh run would undo that.
    """
    summaries = [await _run_member(
        db, run, orchestrator, member, member_input,
        user_id, budget_overrides, trigger_source,
    )]
    attempts = 1
    while (
        summaries[-1].get("status") == "failed"
        and _retryable_failure(summaries[-1])
        and attempts <= max_retries
    ):
        attempts += 1
        summaries.append(await _run_member(
            db, run, orchestrator, member, member_input,
            user_id, budget_overrides, trigger_source,
        ))
    return summaries, attempts


def _member_task(member: dict, input_text: str, previous: str | None = None) -> str:
    """The input one member gets: its task plus context, never a transcript."""
    text = f"Your task (role: {member['role']}): {input_text}"
    if previous:
        text += f"\n\nPrevious step output:\n{previous[:PREVIOUS_OUTPUT_CHARS]}"
    return text + "\n\nReply with only the result of this task."


async def _synthesize(
    db: AnyDB,
    run: dict,
    orchestrator: dict,
    supervisor: dict,
    input_text: str,
    member_results: list[tuple[dict, dict]],
    user_id: str | None,
    budget_overrides: dict | None,
    trigger_source: str | None,
) -> dict:
    """One supervisor run over the member results. Linked as a child run."""
    parts = [f"Original request: {input_text}", "", "Member results:"]
    for member, summary in member_results:
        output = (summary.get("output") or "")[:PREVIOUS_OUTPUT_CHARS]
        if summary.get("status") != "completed":
            output = f"(failed: {summary.get('error') or 'sub-agent run failed'})"
        parts.append(f"## {member['agent_name']} ({member['role']}):\n{output}")
    synthesis_input = (
        "Synthesize these member results into one final answer for the original request.\n\n"
        + "\n".join(parts)
        + "\n\nWrite the final answer from these member results. "
        "Say plainly where a member failed instead of inventing its part."
    )
    result = await agent_runtime.run_agent(
        db, supervisor, synthesis_input,
        session_id=str(run["session_id"]),
        user_id=user_id, store_memory=False,
        budget_overrides=budget_overrides,
        trigger_source=trigger_source,
    )
    child_id = result.get("run_id")
    child_row = await run_store.get_run(db, str(child_id)) if child_id else None
    if child_row is not None:
        await _link_child_run(db, run, orchestrator, child_row)
    summary = _child_summary({
        **result,
        "agent_id": supervisor["id"],
        "agent_name": supervisor.get("name") or "",
    })
    summary["role"] = "supervisor"
    await run_store.add_step(db, run, {
        "kind": "handoff",
        "name": f"synthesize with {supervisor.get('name')}",
        "status": "completed" if result.get("status") == "completed" else "failed",
        "tool_name": "synthesize",
        "tool_args": {"task": "synthesize member results"},
        "input": synthesis_input,
        "output": (result.get("output") or "")[:PREVIOUS_OUTPUT_CHARS],
        "error_message": None if result.get("status") == "completed" else str(result.get("error") or "synthesis failed"),
    })
    return summary


async def _run_sequential(
    db: AnyDB,
    run: dict,
    orchestrator: dict,
    supervisor: dict | None,
    members: list[dict],
    input_text: str,
    user_id: str | None,
    budget_overrides: dict | None,
    trigger_source: str | None,
) -> tuple[str | None, str | None, list[dict], int, str | None]:
    """Members in list order, each on the last one's output.

    Returns (final_output, error, child_runs, member_attempts,
    parked_status). A failed member is recorded as a note in place of
    its output and the chain continues; only a run where every member
    failed is a failed run. A parked member (paused or
    awaiting_approval) stops the chain at once and parks the parent
    too: the parked run is the one to continue, not a fresh retry.
    A parent cancelled mid-run stops the chain the same way, with
    parked_status "cancelled".
    """
    max_retries = int(orchestrator.get("max_retries_per_member", 1) or 0)
    child_runs: list[dict] = []
    member_results: list[tuple[dict, dict]] = []
    attempts = 0
    previous: str | None = None
    previous_name: str | None = None
    failures = 0
    for member in members:
        if await _parent_cancel_requested(db, run):
            return None, "Run cancelled.", child_runs, attempts, "cancelled"
        member_input = _member_task(member, input_text, previous)
        summaries, member_attempts = await _run_member_with_retry(
            db, run, orchestrator, member, member_input,
            user_id, budget_overrides, trigger_source, max_retries,
        )
        attempts += member_attempts
        child_runs.extend(summaries)
        summary = summaries[-1]
        member_results.append((member, summary))
        if summary.get("status") in ("paused", "awaiting_approval"):
            return None, None, child_runs, attempts, str(summary["status"])
        if summary.get("status") == "completed":
            previous = summary.get("output") or ""
            previous_name = member["agent_name"]
        else:
            failures += 1
            previous = (
                f"Previous step ({member['agent_name']}) failed: "
                f"{summary.get('error') or 'sub-agent run failed'}. "
                "Continue with the original request as best you can."
            )
            previous_name = member["agent_name"]
    if await _parent_cancel_requested(db, run):
        return None, "Run cancelled.", child_runs, attempts, "cancelled"
    if failures == len(members):
        return None, "all members failed", child_runs, attempts, None
    if supervisor is not None:
        synthesis = await _synthesize(
            db, run, orchestrator, supervisor, input_text, member_results,
            user_id, budget_overrides, trigger_source,
        )
        child_runs.append(synthesis)
        if await _parent_cancel_requested(db, run):
            return None, "Run cancelled.", child_runs, attempts, "cancelled"
        if synthesis.get("status") in ("paused", "awaiting_approval"):
            return None, None, child_runs, attempts, str(synthesis["status"])
        if synthesis.get("status") == "completed" and synthesis.get("output"):
            return synthesis["output"], None, child_runs, attempts, None
        # Synthesis failed: fall back to the last member output.
    last_ok = next((s for s in reversed(child_runs) if s.get("status") == "completed"), None)
    return (last_ok.get("output") if last_ok else None), None, child_runs, attempts, None


async def _run_parallel(
    db: AnyDB,
    run: dict,
    orchestrator: dict,
    supervisor: dict | None,
    members: list[dict],
    input_text: str,
    user_id: str | None,
    budget_overrides: dict | None,
    trigger_source: str | None,
) -> tuple[str | None, str | None, list[dict], int, str | None]:
    """All members at once on the same input, then combined.

    Returns (final_output, error, child_runs, member_attempts,
    parked_status). Genuinely failed members are retried once,
    sequentially, then recorded as failures and the run synthesizes
    from the rest: a provider outage or guardrail stop is not
    retried, so a run never delegates a member twice for a failure
    a second attempt cannot fix.
    Only a run where every member failed is a failed run. A parked
    member (paused or awaiting_approval) parks the parent too instead
    of being retried with a fresh run, and a parent cancelled mid-run
    stops the run with parked_status "cancelled".
    """
    max_retries = int(orchestrator.get("max_retries_per_member", 1) or 0)
    child_runs: list[dict] = []
    member_results: list[tuple[dict, dict]] = []
    attempts = len(members)

    async def _once(member: dict) -> dict:
        return await _run_member(
            db, run, orchestrator, member, _member_task(member, input_text),
            user_id, budget_overrides, trigger_source,
        )

    first_pass = await asyncio.gather(*[_once(m) for m in members])
    all_summaries: list[dict] = list(first_pass)
    latest: dict[str, dict] = {m["agent_id"]: s for m, s in zip(members, first_pass)}
    # Retries run sequentially after the gather, one per genuinely
    # failed member. Only genuinely failed members retry: a parked
    # member keeps its parked run, and a cancelled member stays
    # cancelled. A provider outage or guardrail stop is not retried.
    for member in members:
        summary = latest[member["agent_id"]]
        retries = 0
        while (
            summary.get("status") == "failed"
            and _retryable_failure(summary)
            and retries < max_retries
        ):
            retries += 1
            attempts += 1
            summary = await _run_member(
                db, run, orchestrator, member, _member_task(member, input_text),
                user_id, budget_overrides, trigger_source,
            )
            latest[member["agent_id"]] = summary
            all_summaries.append(summary)
    child_runs = all_summaries
    member_results = [(m, latest[m["agent_id"]]) for m in members]
    if await _parent_cancel_requested(db, run):
        return None, "Run cancelled.", child_runs, attempts, "cancelled"
    parked = next(
        (s for _, s in member_results if s.get("status") in ("paused", "awaiting_approval")),
        None,
    )
    if parked is not None:
        return None, None, child_runs, attempts, str(parked["status"])
    if all(s.get("status") != "completed" for _, s in member_results):
        return None, "all members failed", child_runs, attempts, None
    if supervisor is not None:
        synthesis = await _synthesize(
            db, run, orchestrator, supervisor, input_text, member_results,
            user_id, budget_overrides, trigger_source,
        )
        child_runs.append(synthesis)
        if await _parent_cancel_requested(db, run):
            return None, "Run cancelled.", child_runs, attempts, "cancelled"
        if synthesis.get("status") in ("paused", "awaiting_approval"):
            return None, None, child_runs, attempts, str(synthesis["status"])
        if synthesis.get("status") == "completed" and synthesis.get("output"):
            return synthesis["output"], None, child_runs, attempts, None
        # Synthesis failed: fall back to the joined member outputs.
    parts = []
    for member, summary in member_results:
        if summary.get("status") == "completed":
            parts.append(f"## {member['agent_name']}\n{summary.get('output') or ''}")
    return "\n\n".join(parts) or None, None, child_runs, attempts, None


async def run_orchestrator(
    db: AnyDB,
    orchestrator: dict,
    input_text: str,
    session_id: str | None = None,
    user_id: str | None = None,
    budget_overrides: dict | None = None,
    max_handoffs: int | None = None,
    existing_run: dict | None = None,
    trigger_source: str | None = None,
) -> dict:
    """Run an orchestrator to completion and return the envelope.

    Returns {orchestrator_run_id, run_id, orchestrator_id, strategy,
    status, output, error, handoffs, max_handoffs, child_runs, usage,
    total_usage}. The parent run row + steps and every child run row
    are already persisted.

    ``existing_run`` lets a caller (background mode) create the parent
    run row first so the run_id is known before the run starts.
    """
    strategy = orchestrator.get("strategy") or "supervisor"
    if strategy == "supervisor":
        if not orchestrator.get("supervisor_agent_id"):
            # The supervisor was deleted and dropped on update: the
            # strategy stays supervisor by design, so the run fails
            # here, clearly, instead of dying inside the team loop
            # on a supervisor that no longer exists.
            raise OrchestratorRunError("supervisor deleted, rebind a supervisor")
        result = await supervisor_service.run_team(
            db, orchestrator, input_text,
            session_id=session_id,
            user_id=user_id,
            budget_overrides=budget_overrides,
            max_handoffs=max_handoffs,
            existing_run=existing_run,
            trigger_source=trigger_source,
            orchestrator_id=str(orchestrator["id"]),
        )
        result["strategy"] = "supervisor"
        return result

    started_mono = time.monotonic()
    supervisor, members = await _load_orchestrator_agents(db, orchestrator)
    # The parent run row and its telemetry event belong to the
    # supervisor when one is set, else the first member.
    run_agent = supervisor if supervisor is not None else members[0]["agent"]

    if existing_run is not None:
        run = existing_run
        run["trigger_source"] = run_store.normalize_trigger_source(
            trigger_source or run.get("trigger_source")
        )
    else:
        run = await run_store.create_run(
            db, run_agent, input_text,
            session_id=session_id, user_id=user_id,
            orchestrator_id=str(orchestrator["id"]),
            trigger_source=trigger_source,
        )
    run["status"] = "running"
    run["started_at"] = now_iso()
    run_store.save_run(db, run)

    child_runs: list[dict] = []
    attempts = 0
    final_content: str | None = None
    error: str | None = None
    parked_status: str | None = None

    try:
        # Input rail, same as a team run: a hit ends the run with
        # zero model spend.
        if guardrails.guardrail_config(run_agent).get("input_rail", True):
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

        if strategy == "sequential":
            final_content, error, child_runs, attempts, parked_status = await _run_sequential(
                db, run, orchestrator, supervisor, members, input_text,
                user_id, budget_overrides, trigger_source,
            )
        elif strategy == "parallel":
            final_content, error, child_runs, attempts, parked_status = await _run_parallel(
                db, run, orchestrator, supervisor, members, input_text,
                user_id, budget_overrides, trigger_source,
            )
        else:
            raise OrchestratorRunError(f"strategy '{strategy}' is not supported")

        if parked_status is None and error is None and not final_content:
            raise OrchestratorRunError("orchestrator produced no output")
    except (BudgetExceededError, InputBlockedError, OrchestratorRunError) as exc:
        error = str(exc)
    except Exception as exc:  # noqa: BLE001 - an orchestrator run failure is a failed run, never a crash
        logger.exception("orchestrator run failed: %s", exc)
        error = str(exc)
    finally:
        # No member links after this point: drop the per-run lock so
        # the registry does not grow one entry per run forever.
        _child_link_locks.pop(str(run["id"]), None)

    usage = {
        "prompt_tokens": run.get("prompt_tokens") or 0,
        "completion_tokens": run.get("completion_tokens") or 0,
        "total_tokens": run.get("total_tokens") or 0,
        "cost_usd": run.get("cost_usd") or 0.0,
    }
    total_usage = {
        "prompt_tokens": usage["prompt_tokens"] + sum(c["usage"]["prompt_tokens"] for c in child_runs),
        "completion_tokens": usage["completion_tokens"] + sum(c["usage"]["completion_tokens"] for c in child_runs),
        "total_tokens": usage["total_tokens"] + sum(c["usage"]["total_tokens"] for c in child_runs),
        "cost_usd": round(usage["cost_usd"] + sum(c["usage"]["cost_usd"] for c in child_runs), 6),
    }
    # A parked member parks the parent with the same status, so the
    # envelope says paused / awaiting_approval instead of failed, and
    # the parked child run stays linked as the one to continue. A
    # cancelled parent ends cancelled, not failed.
    if parked_status == "cancelled":
        status = "cancelled"
        error = error or "Run cancelled."
    elif parked_status in ("paused", "awaiting_approval"):
        status = parked_status
        error = None
    else:
        status = "failed" if error else "completed"
    run_store.finish_run(db, run, status, output=final_content or None, error_message=error)
    try:
        await agent_runtime._record_run_telemetry(db, run, run_agent, status, error)
    except Exception as exc:  # noqa: BLE001 - telemetry must not fail a run
        logger.warning("orchestrator run telemetry record failed: %s", exc)
    return {
        "orchestrator_run_id": str(run["id"]),
        "run_id": str(run["id"]),
        "orchestrator_id": str(orchestrator["id"]),
        "strategy": strategy,
        "status": status,
        "output": final_content or None,
        "error": error,
        "handoffs": attempts,
        "max_handoffs": int(orchestrator.get("max_handoffs") or 10),
        "child_runs": child_runs,
        "usage": usage,
        "total_usage": total_usage,
    }
