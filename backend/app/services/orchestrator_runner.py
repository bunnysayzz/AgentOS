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


def _all_members_failed_error(member_results: list) -> str:
    """Envelope error when every member failed, with the first cause.

    "all members failed" alone hid the provider/key reason that was
    sitting in the child run (#434); name the first failing member
    and its error so the run panel shows what to fix.
    """
    for member, summary in member_results:
        if summary.get("status") != "completed" and summary.get("error"):
            name = member.get("agent_name") or summary.get("agent_name") or "member"
            return f"all members failed; first failure: {name}: {summary['error']}"[:500]
    return "all members failed"


class OrchestratorRunError(Exception):
    """An orchestrator run failed for a reason the caller should report.

    ``run_id`` names the failed parent run row when one was recorded
    (#454), so a caller can link straight to it; None when no row
    could be created (no usable agent left to own it).
    """

    run_id: str | None = None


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
        if supervisor is None or supervisor.get("deleted_at") or str(supervisor.get("workspace_id") or "") != str(orchestrator.get("workspace_id") or ""):
            raise OrchestratorRunError("supervisor agent not found or deleted")
        status_error = agent_service.agent_status_error(supervisor)
        if status_error:
            raise OrchestratorRunError(status_error)
    taken: set[str] = set()
    members: list[dict] = []
    for member in sorted(orchestrator.get("members") or [], key=lambda m: m.get("order", 0)):
        agent = await agent_service.get_agent_by_id(db, str(member["agent_id"]))
        if agent is None or agent.get("deleted_at") or str(agent.get("workspace_id") or "") != str(orchestrator.get("workspace_id") or ""):
            raise OrchestratorRunError(
                f"member agent '{member.get('agent_name') or member.get('agent_id')}' not found or deleted"
            )
        status_error = agent_service.agent_status_error(agent)
        if status_error:
            raise OrchestratorRunError(status_error)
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
        parent_run_id=str(run["id"]),
        orchestrator_id=str(orchestrator["id"]),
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


# ─── Approval-resume state ───────────────────────────────────────
# A sequential/parallel parent never runs a model loop, so it has no
# checkpoint: the checkpoint lives on the parked child run. When a
# member parks, the parent keeps a resume state on its row (JSON-safe
# plain data) so the continue endpoint can pick up the chain after
# the parked child resumes, instead of re-running finished members.
# member_results are stored as plain dicts and rebuilt into
# (member, summary) tuples against the freshly loaded members.


def _stored_member_result(member: dict, summary: dict) -> dict:
    """One finished member result, in the JSON-safe stored form."""
    return {
        "agent_id": str(member.get("agent_id") or ""),
        "agent_name": member.get("agent_name") or "",
        "role": member.get("role") or "",
        "summary": dict(summary),
    }


def _restore_member_results(members: list[dict], stored: list[dict]) -> list[tuple[dict, dict]]:
    """Rebuild (member, summary) tuples from stored results."""
    by_id = {str(m.get("agent_id")): m for m in members}
    restored = []
    for item in stored or []:
        member = by_id.get(str(item.get("agent_id") or ""))
        if member is not None:
            restored.append((member, dict(item.get("summary") or {})))
    return restored


def _replace_child_summary(child_runs: list[dict], run_id: str | None, new_summary: dict) -> list[dict]:
    """Swap a parked child's summary for its continued final one.

    The continued run is the same run id, so its final summary
    replaces the parked one in place: appending would list the same
    child twice and double-count its tokens in the totals.
    """
    replaced = False
    out = []
    for summary in child_runs:
        if not replaced and str(summary.get("run_id") or "") == str(run_id or ""):
            out.append(dict(new_summary))
            replaced = True
        else:
            out.append(summary)
    if not replaced:
        out.append(dict(new_summary))
    return out


def _child_summary_from_row(db: AnyDB, child_row: dict, agent_id: str, agent_name: str, role: str) -> dict:
    """A child summary rebuilt from a stored (already terminal) row.

    Used when the parked child was already continued by another
    caller: the row holds the final output, and the ledger holds the
    full spend for that run id.
    """
    summary = _child_summary({
        "run_id": str(child_row["id"]),
        "agent_id": agent_id,
        "agent_name": agent_name,
        "status": child_row.get("status"),
        "output": child_row.get("output"),
        "error": child_row.get("error_message"),
        "usage": run_store.ledger_usage(db, str(child_row["id"])),
    })
    summary["role"] = role
    return summary


def _sequential_resume_state(index, parked_summary, previous, previous_name, member_results, child_runs, attempts, failures, input_text):
    """Resume state for a sequential chain parked at one member."""
    return {
        "strategy": "sequential",
        "stage": "member",
        "parked_member_index": index,
        "parked_child_run_id": str(parked_summary.get("run_id") or ""),
        "next_member_index": index + 1,
        "previous": previous,
        "previous_name": previous_name,
        "member_results": [_stored_member_result(m, s) for (m, s) in member_results],
        "child_runs": [dict(s) for s in child_runs],
        "attempts": attempts,
        "failures": failures,
        "input_text": input_text,
    }


def _parallel_resume_state(member_results, child_runs, attempts, input_text):
    """Resume state for a parallel run with parked members."""
    parked_ids = [
        str(s.get("run_id") or "")
        for _, s in member_results
        if s.get("status") in ("paused", "awaiting_approval")
    ]
    return {
        "strategy": "parallel",
        "stage": "member",
        "parked_child_run_ids": parked_ids,
        "parked_member_index": None,
        "member_results": [_stored_member_result(m, s) for (m, s) in member_results],
        "child_runs": [dict(s) for s in child_runs],
        "attempts": attempts,
        "input_text": input_text,
    }


def _synthesis_resume_state(strategy, synthesis_summary, previous, previous_name, member_results, child_runs, attempts, failures, input_text):
    """Resume state for a run parked at the supervisor synthesis."""
    return {
        "strategy": strategy,
        "stage": "synthesis",
        "parked_member_index": None,
        "parked_child_run_id": str(synthesis_summary.get("run_id") or ""),
        "next_member_index": None,
        "previous": previous,
        "previous_name": previous_name,
        "member_results": [_stored_member_result(m, s) for (m, s) in member_results],
        "child_runs": [dict(s) for s in child_runs],
        "attempts": attempts,
        "failures": failures,
        "input_text": input_text,
    }


async def _finish_orchestrator_run(
    db: AnyDB,
    run: dict,
    run_agent: dict,
    orchestrator: dict,
    strategy: str,
    final_content: str | None,
    error: str | None,
    child_runs: list[dict],
    attempts: int,
    parked_status: str | None,
    resume_state: dict | None,
) -> dict:
    """Finish the parent run row and build the envelope.

    A parked run keeps its resume state on the row so the continue
    endpoint can pick up where it stopped; a terminal run clears it.
    """
    usage = {
        "prompt_tokens": run.get("prompt_tokens") or 0,
        "completion_tokens": run.get("completion_tokens") or 0,
        "total_tokens": run.get("total_tokens") or 0,
        "cost_usd": run.get("cost_usd") or 0.0,
        "duration_ms": run.get("duration_ms"),
    }
    total_usage = {
        "prompt_tokens": usage["prompt_tokens"] + sum(c["usage"]["prompt_tokens"] for c in child_runs),
        "completion_tokens": usage["completion_tokens"] + sum(c["usage"]["completion_tokens"] for c in child_runs),
        "total_tokens": usage["total_tokens"] + sum(c["usage"]["total_tokens"] for c in child_runs),
        "cost_usd": round(usage["cost_usd"] + sum(c["usage"]["cost_usd"] for c in child_runs), 8),
        "duration_ms": run.get("duration_ms"),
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
    run["orchestrator_resume"] = resume_state if status in ("paused", "awaiting_approval") else None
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
    return text + (
        "\n\nUse your tools when the task needs live data, "
        "then reply with only the result of this task."
    )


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
        parent_run_id=str(run["id"]),
        orchestrator_id=str(orchestrator["id"]),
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
    resume: dict | None = None,
) -> tuple[str | None, str | None, list[dict], int, str | None, dict | None]:
    """Members in list order, each on the last one's output.

    Returns (final_output, error, child_runs, member_attempts,
    parked_status, resume_state). A failed member is recorded as a note in place of
    its output and the chain continues; only a run where every member
    failed is a failed run. A parked member (paused or
    awaiting_approval) stops the chain at once and parks the parent
    too: the parked run is the one to continue, not a fresh retry.
    A parent cancelled mid-run stops the chain the same way, with
    parked_status "cancelled".

    ``resume`` restarts the chain after a parked member was continued:
    it carries the members already done, the chain context, and the
    member to start from, so the parent picks up where it parked
    instead of re-running members that already finished.
    """
    max_retries = int(orchestrator.get("max_retries_per_member", 1) or 0)
    if resume is None:
        start_index = 0
        child_runs: list[dict] = []
        member_results: list[tuple[dict, dict]] = []
        attempts = 0
        previous: str | None = None
        previous_name: str | None = None
        failures = 0
    else:
        start_index = int(resume.get("next_member_index") or 0)
        child_runs = list(resume.get("child_runs") or [])
        member_results = list(resume.get("member_results") or [])
        attempts = int(resume.get("attempts") or 0)
        previous = resume.get("previous")
        previous_name = resume.get("previous_name")
        failures = int(resume.get("failures") or 0)
    for index in range(start_index, len(members)):
        member = members[index]
        if await _parent_cancel_requested(db, run):
            return None, "Run cancelled.", child_runs, attempts, "cancelled", None
        member_input = _member_task(member, input_text, previous)
        summaries, member_attempts = await _run_member_with_retry(
            db, run, orchestrator, member, member_input,
            user_id, budget_overrides, trigger_source, max_retries,
        )
        attempts += member_attempts
        child_runs.extend(summaries)
        summary = summaries[-1]
        if summary.get("status") in ("paused", "awaiting_approval"):
            return None, None, child_runs, attempts, str(summary["status"]), _sequential_resume_state(
                index, summary, previous, previous_name, member_results, child_runs,
                attempts, failures, input_text,
            )
        member_results.append((member, summary))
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
        return None, "Run cancelled.", child_runs, attempts, "cancelled", None
    if failures == len(members):
        return None, _all_members_failed_error(member_results), child_runs, attempts, None, None
    if supervisor is not None:
        synthesis = await _synthesize(
            db, run, orchestrator, supervisor, input_text, member_results,
            user_id, budget_overrides, trigger_source,
        )
        child_runs.append(synthesis)
        if await _parent_cancel_requested(db, run):
            return None, "Run cancelled.", child_runs, attempts, "cancelled", None
        if synthesis.get("status") in ("paused", "awaiting_approval"):
            return None, None, child_runs, attempts, str(synthesis["status"]), _synthesis_resume_state(
                "sequential", synthesis, previous, previous_name, member_results,
                child_runs, attempts, failures, input_text,
            )
        if synthesis.get("status") == "completed" and synthesis.get("output"):
            return synthesis["output"], None, child_runs, attempts, None, None
        # Synthesis failed: fall back to the last member output.
    last_ok = next((s for s in reversed(child_runs) if s.get("status") == "completed"), None)
    return (last_ok.get("output") if last_ok else None), None, child_runs, attempts, None, None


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
    resume: dict | None = None,
) -> tuple[str | None, str | None, list[dict], int, str | None, dict | None]:
    """All members at once on the same input, then combined.

    Returns (final_output, error, child_runs, member_attempts,
    parked_status, resume_state). Genuinely failed members are retried once,
    sequentially, then recorded as failures and the run synthesizes
    from the rest: a provider outage or guardrail stop is not
    retried, so a run never delegates a member twice for a failure
    a second attempt cannot fix.
    Only a run where every member failed is a failed run. A parked
    member (paused or awaiting_approval) parks the parent too instead
    of being retried with a fresh run, and a parent cancelled mid-run
    stops the run with parked_status "cancelled".

    ``resume`` restarts after parked members were continued: it
    carries the latest result per member, so the run picks up where
    it parked instead of re-running members that already finished.
    """
    max_retries = int(orchestrator.get("max_retries_per_member", 1) or 0)
    if resume is None:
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
    else:
        child_runs = list(resume.get("child_runs") or [])
        member_results = list(resume.get("member_results") or [])
        attempts = int(resume.get("attempts") or 0)
    if await _parent_cancel_requested(db, run):
        return None, "Run cancelled.", child_runs, attempts, "cancelled", None
    parked = next(
        (s for _, s in member_results if s.get("status") in ("paused", "awaiting_approval")),
        None,
    )
    if parked is not None:
        return None, None, child_runs, attempts, str(parked["status"]), _parallel_resume_state(
            member_results, child_runs, attempts, input_text,
        )
    if all(s.get("status") != "completed" for _, s in member_results):
        return None, _all_members_failed_error(member_results), child_runs, attempts, None, None
    if supervisor is not None:
        synthesis = await _synthesize(
            db, run, orchestrator, supervisor, input_text, member_results,
            user_id, budget_overrides, trigger_source,
        )
        child_runs.append(synthesis)
        if await _parent_cancel_requested(db, run):
            return None, "Run cancelled.", child_runs, attempts, "cancelled", None
        if synthesis.get("status") in ("paused", "awaiting_approval"):
            return None, None, child_runs, attempts, str(synthesis["status"]), _synthesis_resume_state(
                "parallel", synthesis, None, None, member_results,
                child_runs, attempts, 0, input_text,
            )
        if synthesis.get("status") == "completed" and synthesis.get("output"):
            return synthesis["output"], None, child_runs, attempts, None, None
        # Synthesis failed: fall back to the joined member outputs.
    parts = []
    for member, summary in member_results:
        if summary.get("status") == "completed":
            parts.append(f"## {member['agent_name']}\n{summary.get('output') or ''}")
    return "\n\n".join(parts) or None, None, child_runs, attempts, None, None


async def _record_failed_run(
    db: AnyDB,
    orchestrator: dict,
    input_text: str,
    error: str,
    *,
    session_id: str | None = None,
    user_id: str | None = None,
    existing_run: dict | None = None,
    trigger_source: str | None = None,
) -> str | None:
    """Persist a failed parent run for a pre-run validation failure (#454).

    A draft/paused/deleted member used to raise before any run row
    existed, so the runs list showed nothing for a run the user had
    just started and seen fail. The row belongs to the supervisor
    when one still exists, else the first member that still exists
    (a draft member can own the row; it just cannot run). Returns
    the run id, or None when no agent is left to own a row or the
    write itself failed: recording must never mask the real error.
    """
    try:
        run = existing_run
        if run is None:
            run_agent = None
            candidate_ids = [orchestrator.get("supervisor_agent_id")] + [
                m.get("agent_id")
                for m in sorted(
                    orchestrator.get("members") or [],
                    key=lambda m: m.get("order", 0),
                )
            ]
            for candidate_id in candidate_ids:
                if not candidate_id:
                    continue
                agent = await agent_service.get_agent_by_id(db, str(candidate_id))
                if agent is not None and not agent.get("deleted_at"):
                    run_agent = agent
                    break
            if run_agent is None:
                return None
            run = await run_store.create_run(
                db, run_agent, input_text,
                session_id=session_id, user_id=user_id,
                orchestrator_id=str(orchestrator["id"]),
                trigger_source=trigger_source,
            )
        fresh = await run_store.get_run(db, str(run["id"])) or run
        if fresh.get("status") not in ("completed", "failed", "cancelled"):
            fresh["started_at"] = fresh.get("started_at") or now_iso()
            run_store.finish_run(db, fresh, "failed", error_message=error)
        return str(run["id"])
    except Exception:  # noqa: BLE001 - recording never masks the run error
        logger.exception("could not record failed orchestrator run")
        return None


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
        try:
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
        except supervisor_service.TeamRunError as exc:
            # run_team raises TeamRunError for pre-run failures (a
            # member/supervisor that is gone, paused, or has no usable
            # provider). The orchestrator endpoint only maps
            # OrchestratorRunError to a readable 400; letting
            # TeamRunError escape landed as a generic 500 with the
            # cause only in logs (#434). Record the failed run first
            # (#454): validation used to raise before any row existed,
            # so the runs list showed nothing for the failed start.
            err = OrchestratorRunError(str(exc))
            err.run_id = await _record_failed_run(
                db, orchestrator, input_text, str(exc),
                session_id=session_id, user_id=user_id,
                existing_run=existing_run, trigger_source=trigger_source,
            )
            raise err from exc
        except OrchestratorRunError as exc:
            exc.run_id = await _record_failed_run(
                db, orchestrator, input_text, str(exc),
                session_id=session_id, user_id=user_id,
                existing_run=existing_run, trigger_source=trigger_source,
            )
            raise
        except Exception as exc:  # noqa: BLE001 - surface the cause, never a bare 500
            logger.exception("supervisor orchestrator run failed: %s", exc)
            err = OrchestratorRunError(f"orchestrator run failed: {exc}"[:500])
            err.run_id = await _record_failed_run(
                db, orchestrator, input_text, str(err),
                session_id=session_id, user_id=user_id,
                existing_run=existing_run, trigger_source=trigger_source,
            )
            raise err from exc
        result["strategy"] = "supervisor"
        return result

    started_mono = time.monotonic()
    try:
        supervisor, members = await _load_orchestrator_agents(db, orchestrator)
    except OrchestratorRunError as exc:
        # Draft/paused/deleted member (#454): record the failed run
        # so the runs list includes it, then keep the readable error.
        exc.run_id = await _record_failed_run(
            db, orchestrator, input_text, str(exc),
            session_id=session_id, user_id=user_id,
            existing_run=existing_run, trigger_source=trigger_source,
        )
        raise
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
    resume_state: dict | None = None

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
            final_content, error, child_runs, attempts, parked_status, resume_state = await _run_sequential(
                db, run, orchestrator, supervisor, members, input_text,
                user_id, budget_overrides, trigger_source,
            )
        elif strategy == "parallel":
            final_content, error, child_runs, attempts, parked_status, resume_state = await _run_parallel(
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

    return await _finish_orchestrator_run(
        db, run, run_agent, orchestrator, strategy,
        final_content, error, child_runs, attempts, parked_status, resume_state,
    )


async def resume_orchestrator(
    db: AnyDB,
    orchestrator: dict,
    run: dict,
    user_id: str | None,
    decision: dict | None,
    trigger_source: str | None = None,
) -> dict | None:
    """Continue a parked sequential/parallel orchestrator run.

    The parent run never ran a model loop, so it has no checkpoint:
    the checkpoint lives on the parked child run. This continues
    that child with the decision, then resumes the member chain
    after it, so the remaining members run in order. Returns the
    same envelope as :func:`run_orchestrator`.

    Returns None when there is no parked child to resume (no resume
    state, a supervisor strategy, or the parked child is gone): the
    caller then reports the honest no-checkpoint error instead of
    re-running anything. Raises :class:`OrchestratorRunError` when
    the resume itself is broken (e.g. a member was deleted since
    the run parked).
    """
    state = run.get("orchestrator_resume") or {}
    strategy = orchestrator.get("strategy") or "sequential"
    if strategy == "supervisor" or not state or state.get("strategy") != strategy:
        return None
    supervisor, members = await _load_orchestrator_agents(db, orchestrator)
    run_agent = supervisor if supervisor is not None else members[0]["agent"]
    input_text = state.get("input_text") or run.get("input") or ""
    trigger_source = trigger_source or run.get("trigger_source")

    # The parked child and its agent: the member that parked, or the
    # supervisor when the run parked at the synthesis.
    parked_member = None
    parked_role = "supervisor"
    if state.get("stage") == "synthesis":
        parked_agent = supervisor
        parked_id = state.get("parked_child_run_id")
    elif strategy == "sequential":
        parked_index = state.get("parked_member_index")
        if parked_index is None or int(parked_index) >= len(members):
            return None
        parked_member = members[int(parked_index)]
        parked_agent = parked_member["agent"]
        parked_role = parked_member["role"]
        parked_id = state.get("parked_child_run_id")
    else:
        parked_ids = [str(pid) for pid in (state.get("parked_child_run_ids") or []) if pid]
        if not parked_ids:
            return None
        parked_id = parked_ids[0]
        for item in state.get("member_results") or []:
            if str((item.get("summary") or {}).get("run_id") or "") == str(parked_id):
                parked_member = next(
                    (m for m in members if str(m.get("agent_id")) == str(item.get("agent_id"))),
                    None,
                )
                break
        if parked_member is None:
            return None
        parked_agent = parked_member["agent"]
        parked_role = parked_member["role"]
    if parked_agent is None:
        return None
    child_row = await run_store.get_run(db, str(parked_id)) if parked_id else None
    if child_row is None:
        return None

    run["status"] = "running"
    run["completed_at"] = None
    run_store.save_run(db, run)
    final_content: str | None = None
    error: str | None = None
    parked_status: str | None = None
    resume_state: dict | None = None
    child_runs: list[dict] = list(state.get("child_runs") or [])
    attempts = int(state.get("attempts") or 0)
    try:
        if child_row.get("status") in ("paused", "awaiting_approval"):
            result = await agent_runtime.continue_run(
                db, child_row, parked_agent, user_id=user_id, decision=decision,
            )
            run_store.refresh_child_usage(db, run)
            if result.get("status") in ("paused", "awaiting_approval"):
                # Parked again on a second approval gate in the same
                # member: the parent parks again with the same state
                # (the parked child id is unchanged).
                parked_summary = _child_summary({
                    **result,
                    "agent_id": (parked_member or {}).get("agent_id") or (supervisor or {}).get("id") or "",
                    "agent_name": (parked_member or {}).get("agent_name") or (supervisor or {}).get("name") or "",
                })
                parked_summary["role"] = parked_role
                child_runs = _replace_child_summary(child_runs, parked_id, parked_summary)
                return await _finish_orchestrator_run(
                    db, run, run_agent, orchestrator, strategy,
                    None, None, child_runs, attempts, str(result["status"]), dict(state),
                )
            child_summary = _child_summary({
                **result,
                "agent_id": (parked_member or {}).get("agent_id") or (supervisor or {}).get("id") or "",
                "agent_name": (parked_member or {}).get("agent_name") or (supervisor or {}).get("name") or "",
            })
            child_summary["role"] = parked_role
        else:
            # Already terminal: the parked child was continued directly
            # by another caller. Pick up its stored result instead of
            # re-running it.
            child_summary = _child_summary_from_row(
                db, child_row,
                (parked_member or {}).get("agent_id") or (supervisor or {}).get("id") or "",
                (parked_member or {}).get("agent_name") or (supervisor or {}).get("name") or "",
                parked_role,
            )
        if state.get("stage") == "synthesis":
            child_runs = _replace_child_summary(child_runs, parked_id, child_summary)
            if child_summary.get("status") == "completed" and child_summary.get("output"):
                final_content, error = child_summary.get("output"), None
            else:
                # Synthesis failed: fall back to the last member output.
                last_ok = next(
                    (s for s in reversed(child_runs) if s.get("status") == "completed"), None,
                )
                final_content = last_ok.get("output") if last_ok else None
                error = None
            return await _finish_orchestrator_run(
                db, run, run_agent, orchestrator, strategy,
                final_content, error, child_runs, attempts, None, None,
            )
        if strategy == "sequential":
            member_results = _restore_member_results(members, state.get("member_results") or [])
            child_runs = _replace_child_summary(child_runs, parked_id, child_summary)
            failures = int(state.get("failures") or 0)
            previous = state.get("previous")
            previous_name = state.get("previous_name")
            member_results.append((parked_member, child_summary))
            if child_summary.get("status") == "completed":
                previous = child_summary.get("output") or ""
                previous_name = parked_member["agent_name"]
            else:
                failures += 1
                previous = (
                    f"Previous step ({parked_member['agent_name']}) failed: "
                    f"{child_summary.get('error') or 'sub-agent run failed'}. "
                    "Continue with the original request as best you can."
                )
                previous_name = parked_member["agent_name"]
            final_content, error, child_runs, attempts, parked_status, resume_state = await _run_sequential(
                db, run, orchestrator, supervisor, members, input_text,
                user_id, None, trigger_source,
                resume={
                    "next_member_index": int(state.get("next_member_index") or 0),
                    "previous": previous,
                    "previous_name": previous_name,
                    "member_results": member_results,
                    "child_runs": child_runs,
                    "attempts": attempts,
                    "failures": failures,
                },
            )
        else:
            member_results = _restore_member_results(members, state.get("member_results") or [])
            member_results = [
                (m, child_summary if str(s.get("run_id") or "") == str(parked_id) else s)
                for (m, s) in member_results
            ]
            child_runs = _replace_child_summary(child_runs, parked_id, child_summary)
            final_content, error, child_runs, attempts, parked_status, resume_state = await _run_parallel(
                db, run, orchestrator, supervisor, members, input_text,
                user_id, None, trigger_source,
                resume={
                    "member_results": member_results,
                    "child_runs": child_runs,
                    "attempts": attempts,
                },
            )
        if parked_status is None and error is None and not final_content:
            raise OrchestratorRunError("orchestrator produced no output")
    except (BudgetExceededError, InputBlockedError, OrchestratorRunError) as exc:
        error = str(exc)
        final_content, parked_status, resume_state = None, None, None
    except Exception as exc:  # noqa: BLE001 - a resume failure is a failed run, never a crash
        logger.exception("orchestrator resume failed: %s", exc)
        error = str(exc)
        final_content, parked_status, resume_state = None, None, None
    finally:
        # No member links after this point: drop the per-run lock so
        # the registry does not grow one entry per run forever.
        _child_link_locks.pop(str(run["id"]), None)
    return await _finish_orchestrator_run(
        db, run, run_agent, orchestrator, strategy,
        final_content, error, child_runs, attempts, parked_status, resume_state,
    )
