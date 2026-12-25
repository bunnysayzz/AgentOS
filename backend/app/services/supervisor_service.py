"""Supervisor teams (Phase 5 super-agents).

A supervisor is an agent whose tools are sub-agent runs, exactly the
LangGraph ``create_supervisor`` shape: the supervisor does no real work
itself, it reads the task, picks a member, delegates with a
``delegate_to_<member>`` tool call, reads the result, and either
delegates again or finishes with a synthesis. Supervisor only, one
level deep: a member run is a plain single-agent run through
``agent_runtime.run_agent``, never another team run, so delegation
cannot nest and cannot recurse.

Routing is on a tool call, never on prose. The model must emit a
``delegate_to_<member>`` call for anything to happen; a sentence
naming a member is not routing and the run ends with no work done
only if the supervisor then also gives a final answer, which is its
own choice, not a silent drop.

The supervisor runs on the one ReAct loop in ``agent_runtime``: the
``delegate_to_<member>`` tools are virtual tools handed to
``run_agent_stream`` with a handler each, and this module owns no
model loop of its own. The input rail, budget check and reservation,
model turns and output rail all come from that loop. The handler
below holds the guards that stop the failure modes from the research
report:

- handoff cap in state: ``max_handoffs`` per run (team default 10).
  At the cap the supervisor gets the cap error as a tool result and
  finishes from what it has, then the run ends.
- task summary, not full history: a worker gets its task plus the
  original request in one short line, never the supervisor transcript.
  That keeps the token bill linear in tasks, not in handoffs.
- hard exit: a member that finished its task is never delegated to
  again in the same run, and the same member is never picked twice in
  a row after a success. Two agents cannot ping-pong a task forever.
- a failing sub-agent fails its task, not the whole run: the failure
  comes back as a tool result, the supervisor can retry that member
  once (``max_retries_per_member``, default 1) or report the failure
  in its final answer.

Each delegation is a first-class run in the trace store from Phase 1,
with its own run id, tokens and cost, linked by ``parent_run_id`` on
the child row and ``child_run_ids`` on the parent row. The parent
trace links both child run ids with their own costs.
"""

import logging
import time

from app.core.db import AnyDB, now_iso
from app.schemas.mcp import ChatMessage
from app.services import agent_runtime, agent_service, guardrails, run_store
from app.services.guardrails import BudgetExceededError, InputBlockedError

logger = logging.getLogger(__name__)

# A worker gets its task plus this much of the original request, never
# the supervisor transcript.
TASK_CONTEXT_CHARS = 500
# What the supervisor sees back from a worker: the result, capped so
# one long worker output does not blow up the supervisor context.
WORKER_RESULT_CHARS = 4000


class TeamRunError(Exception):
    """A team run failed for a reason the caller should report."""


def _delegate_schema(member: dict) -> dict:
    return {
        "type": "function",
        "function": {
            "name": member["tool_name"],
            "description": (
                f"Delegate a task to {member['agent_name']} "
                f"(role: {member['role']}). {member.get('description') or ''} "
                "Pass a short, self-contained task. The worker runs on its "
                "own and returns only its result."
            )[:1024],
            "parameters": {
                "type": "object",
                "properties": {
                    "task": {
                        "type": "string",
                        "description": "The task for this member, in one or two sentences.",
                    },
                    "context": {
                        "type": "string",
                        "description": "Facts the member needs that are not in the task: ids, names, earlier results. Raw values, not a summary of a summary.",
                    },
                    "constraints": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Hard limits for this task, e.g. read-only, budget, format.",
                    },
                    "expected_output": {
                        "type": "string",
                        "description": "What a finished result looks like, so the member knows when it is done.",
                    },
                    "artifacts": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Artifact ids or urls the member should read or produce.",
                    },
                },
                "required": ["task"],
            },
        },
    }


def _supervisor_instructions(team: dict, members: list[dict]) -> str:
    lines = [
        "You are the supervisor of a team. You do no real work yourself.",
        "Your job is to split the task, delegate each part to the right member, then write the final answer from their results.",
        "",
        "Members (delegate with a tool call, never by writing their name in prose):",
    ]
    for member in members:
        lines.append(
            f"- {member['tool_name']}: {member['agent_name']} "
            f"(role: {member['role']})"
            + (f" - {member['description']}" if member.get("description") else "")
        )
    lines.extend([
        "",
        "Rules:",
        "- Delegate with a tool call. A sentence naming a member does nothing.",
        "- Give each member a short, self-contained task. Do not paste the conversation.",
        "- Never delegate to a member that already finished its task. Never send a task back to a previous agent.",
        "- If a member fails, you may retry that member once, or report the failure in your final answer. A failed member does not fail the whole run.",
        "- When every part is done, or nothing more can be delegated, write the final answer yourself and stop. Do not delegate after that.",
        f"- You have at most {team.get('max_handoffs') or 10} delegations in this run.",
    ])
    return "\n".join(lines)


async def _load_team_agents(db: AnyDB, team: dict) -> tuple[dict, dict[str, dict]]:
    """Load the supervisor and member agents fresh. Fail fast on a missing one.

    The member name and delegate tool name are re-derived from the live
    agent at every run, not read from the stored team row: if an agent
    is renamed, the supervisor instructions and the tool names follow
    the new name with no team edit and no code change. The stored row
    keeps its names as a fallback for display only.
    """
    from app.services.agent_team_service import delegate_tool_name

    supervisor = await agent_service.get_agent_by_id(db, str(team["supervisor_agent_id"]))
    if supervisor is None or supervisor.get("deleted_at") or str(supervisor.get("workspace_id") or "") != str(team.get("workspace_id") or ""):
        raise TeamRunError("supervisor agent not found or deleted")
    status_error = agent_service.agent_status_error(supervisor)
    if status_error:
        raise TeamRunError(status_error)
    taken: set[str] = set()
    members: dict[str, dict] = {}
    for member in team.get("members") or []:
        agent = await agent_service.get_agent_by_id(db, str(member["agent_id"]))
        if agent is None or agent.get("deleted_at") or str(agent.get("workspace_id") or "") != str(team.get("workspace_id") or ""):
            raise TeamRunError(f"member agent '{member.get('agent_name') or member.get('agent_id')}' not found or deleted")
        status_error = agent_service.agent_status_error(agent)
        if status_error:
            raise TeamRunError(status_error)
        fresh = {
            **member,
            "agent_name": agent.get("name") or member.get("agent_name"),
            "tool_name": delegate_tool_name(agent.get("name") or "member", taken),
            "agent": agent,
        }
        members[fresh["tool_name"]] = fresh
    if not members:
        raise TeamRunError("team has no members")
    return supervisor, members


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


async def team_run_trace(db: AnyDB, run: dict, redact_content: bool = False) -> dict:
    """Parent trace with each child run expanded, steps included."""
    return await _parent_run_trace(db, run, redact_content=redact_content)


async def orchestrator_run_trace(db: AnyDB, run: dict, redact_content: bool = False) -> dict:
    """Parent trace for an orchestrator run, child runs expanded."""
    return await _parent_run_trace(db, run, redact_content=redact_content)


async def _parent_run_trace(db: AnyDB, run: dict, redact_content: bool = False) -> dict:
    """Parent trace with each child run expanded, steps included."""
    steps = await run_store.list_steps(db, str(run["id"]))
    child_runs = []
    for child_id in run.get("child_run_ids") or []:
        child = await run_store.get_run(db, str(child_id))
        if child is None:
            continue
        child_steps = await run_store.list_steps(db, str(child["id"]))
        child_runs.append(run_store.public_run(child, child_steps, db=db, redact_content=redact_content))
    return run_store.public_run(run, steps, child_runs=child_runs, db=db, redact_content=redact_content)


async def run_team(
    db: AnyDB,
    team: dict,
    input_text: str,
    session_id: str | None = None,
    user_id: str | None = None,
    budget_overrides: dict | None = None,
    max_handoffs: int | None = None,
    existing_run: dict | None = None,
    trigger_source: str | None = None,
    orchestrator_id: str | None = None,
    execution_id: str | None = None,
    parent_run_id: str | None = None,
) -> dict:
    """Run a team to completion and return the team envelope.

    Returns {team_run_id, run_id, team_id, status, output, error,
    handoffs, max_handoffs, child_runs, usage, total_usage}. The parent
    run row + steps and every child run row are already persisted.

    The supervisor runs on the single ReAct loop in
    ``agent_runtime``: its ``delegate_to_<member>`` tools are virtual
    tools with a handler each, and this function only builds those
    tools and reads the envelope back out of the run result. The loop
    finishes the run row and records telemetry; this function never
    finishes it a second time.

    ``existing_run`` lets a caller (background mode, the scheduler)
    create the parent run row first so the run_id is known before the
    loop starts; the loop then reuses that row instead of creating one.

    ``orchestrator_id`` is set by the orchestrator runner when a
    supervisor-strategy orchestrator runs through this loop: the
    parent and child rows are tagged with the orchestrator id instead
    of a team id, and the envelope carries ``orchestrator_run_id`` /
    ``orchestrator_id`` alongside the team keys. Team behaviour is
    unchanged when it is absent.
    """
    supervisor, members = await _load_team_agents(db, team)
    budget = agent_runtime.resolve_budget(supervisor, budget_overrides)
    handoff_cap = max_handoffs if max_handoffs is not None else int(team.get("max_handoffs") or 10)
    handoff_cap = max(1, min(handoff_cap, 25))
    max_retries = int(team.get("max_retries_per_member", 1) or 0)

    if existing_run is not None:
        run = existing_run
        run["trigger_source"] = run_store.normalize_trigger_source(
            trigger_source or run.get("trigger_source")
        )
    else:
        run = await run_store.create_run(
            db, supervisor, input_text,
            session_id=session_id, user_id=user_id,
            team_id=None if orchestrator_id else str(team["id"]),
            orchestrator_id=orchestrator_id,
            # A workflow team node runs inside a workflow execution:
            # the parent run carries the execution id so its telemetry
            # event links to the workflow trace instead of its own run.
            execution_id=execution_id,
            # Workflow team nodes link the team parent run to the
            # workflow execution like agent/orchestrator nodes do,
            # so history and finish totals find it the same way.
            parent_run_id=parent_run_id,
            trigger_source=trigger_source,
        )
    run["status"] = "running"
    run["started_at"] = now_iso()
    run_store.save_run(db, run)

    child_runs: list[dict] = []
    state = {
        "handoffs": 0,
        "completed_members": set(),
        "failed_retries": {},
        "last_member": None,
        "last_outcome_ok": None,
    }

    async def _delegate(member: dict, args: dict) -> dict:
        """One delegate tool call: guards first, then the member run.

        Returns the exact dict the supervisor model sees. A failure
        here fails the task, never the run: the supervisor gets the
        error back and can retry once or report it.
        """
        fn_name = member["tool_name"]
        task = str((args or {}).get("task") or "").strip()
        if not task:
            return {"ok": False, "error": f"{fn_name} needs a task. Pass a short, self-contained task."}
        if fn_name in state["completed_members"]:
            return {
                "ok": False,
                "error": (
                    f"{member['agent_name']} already finished its task. "
                    "Never return a task to a previous agent: pick another member or write the final answer."
                ),
            }
        if (
            fn_name == state["last_member"] and state["last_outcome_ok"] is False
            and state["failed_retries"].get(fn_name, 0) >= max_retries
        ):
            return {
                "ok": False,
                "error": (
                    f"{member['agent_name']} already failed and was retried. "
                    "Pick another member or report the failure in your final answer."
                ),
            }
        if state["handoffs"] >= handoff_cap:
            return {
                "ok": False,
                "error": (
                    f"Handoff cap reached ({handoff_cap}). No more delegations: "
                    "write the final answer from the results so far."
                ),
            }
        # Delegating to the member that just failed is the one retry
        # that member gets. The failure itself is not a retry:
        # counting it would use up the retry before it ever runs.
        if fn_name == state["last_member"] and state["last_outcome_ok"] is False:
            state["failed_retries"][fn_name] = state["failed_retries"].get(fn_name, 0) + 1
        state["handoffs"] += 1
        delegated_at = time.monotonic()
        # Typed handoff: the member sees exactly these fields, and the
        # same object lands on the trace step, so what the next agent
        # saw is inspectable instead of a summary of a summary.
        handoff = {
            "from_agent": "supervisor",
            "to_agent": member["agent_name"],
            "to_agent_id": member["agent_id"],
            "role": member["role"],
            "task": task,
            "context": str((args or {}).get("context") or "").strip() or None,
            "constraints": [str(c) for c in ((args or {}).get("constraints") or []) if str(c).strip()],
            "expected_output": str((args or {}).get("expected_output") or "").strip() or None,
            "artifacts": [str(a) for a in ((args or {}).get("artifacts") or []) if str(a).strip()],
            "original_request": input_text[:TASK_CONTEXT_CHARS],
        }
        parts = [f"Task from your supervisor ({team.get('name')}): {task}"]
        if handoff["context"]:
            parts.append(f"Context:\n{handoff['context']}")
        if handoff["constraints"]:
            parts.append("Constraints:\n" + "\n".join(f"- {c}" for c in handoff["constraints"]))
        if handoff["expected_output"]:
            parts.append(f"Expected output: {handoff['expected_output']}")
        if handoff["artifacts"]:
            parts.append("Artifacts:\n" + "\n".join(f"- {a}" for a in handoff["artifacts"]))
        parts.append(f"Original request: {handoff['original_request']}")
        parts.append("Reply with only the result of this task.")
        worker_input = "\n\n".join(parts)
        try:
            result = await agent_runtime.run_agent(
                db, member["agent"], worker_input,
                session_id=str(run["session_id"]),
                user_id=user_id, store_memory=False,
                trigger_source=trigger_source,
            )
        except Exception as exc:  # noqa: BLE001 - a member crash fails its task, not the run
            # run_agent normally returns a failed envelope (provider
            # 401 included); if it ever raises instead, the supervisor
            # still gets the cause as a tool result instead of the
            # whole run dying as a generic 500 (#434).
            logger.exception("member run for %s raised: %s", member["agent_name"], exc)
            result = {
                "run_id": None,
                "status": "failed",
                "output": None,
                "error": (
                    f"{member['agent_name']} could not run: {exc}. "
                    "Check that agent's provider and model in Providers, "
                    "then retry."
                )[:500],
                "usage": {},
            }
        child_id = result.get("run_id")
        child_row = await run_store.get_run(db, str(child_id)) if child_id else None
        if child_row is not None:
            child_row["parent_run_id"] = str(run["id"])
            child_row["handoff"] = handoff
            if orchestrator_id:
                child_row["orchestrator_id"] = orchestrator_id
                child_row["team_id"] = None
            else:
                child_row["team_id"] = str(team["id"])
            run_store.save_run(db, child_row)
            run["child_run_ids"] = list(run.get("child_run_ids") or []) + [str(child_id)]
            # Child totals are recomputed from the children's ledger
            # rows, never accumulated from child row fields.
            run_store.refresh_child_usage(db, run)
        summary = _child_summary({
            **result,
            "agent_id": member["agent_id"],
            "agent_name": member["agent_name"],
        })
        summary["role"] = member["role"]
        child_runs.append(summary)
        ok = result.get("status") == "completed"
        state["last_member"] = fn_name
        state["last_outcome_ok"] = ok
        if ok:
            state["completed_members"].add(fn_name)
        await run_store.add_step(db, run, {
            "kind": "handoff",
            "name": f"delegate to {member['agent_name']}",
            "status": "completed" if ok else "failed",
            "tool_name": fn_name,
            "tool_args": {k: v for k, v in handoff.items() if k != "original_request"},
            "handoff": handoff,
            "input": task,
            "output": (
                (result.get("output") or "")[:WORKER_RESULT_CHARS]
                if ok else (result.get("error") or "sub-agent run failed")
            ),
            "duration_ms": int((time.monotonic() - delegated_at) * 1000),
            "error_message": None if ok else str(result.get("error") or "sub-agent run failed"),
        })
        if ok:
            return {
                "ok": True,
                "agent": member["agent_name"],
                "role": member["role"],
                "run_id": child_id,
                "output": (result.get("output") or "")[:WORKER_RESULT_CHARS],
                "usage": summary["usage"],
            }
        return {
            "ok": False,
            "agent": member["agent_name"],
            "role": member["role"],
            "run_id": child_id,
            "error": result.get("error") or "sub-agent run failed",
            "usage": summary["usage"],
            "note": (
                "This task failed, not the whole run. "
                "You may retry this member once or report the failure."
            ),
        }

    def _handler_for(member: dict):
        async def handle(args: dict) -> dict:
            return await _delegate(member, args)
        return handle

    extra_tools = []
    for member in members.values():
        schema = _delegate_schema(member)
        schema["handler"] = _handler_for(member)
        extra_tools.append(schema)

    # One supervisor turn costs three trace steps (model + handoff +
    # tool) where the single-loop step budget assumes two, so the step
    # budget is sized for the delegations this run may make: the old
    # allowance, plus one handoff step per delegation, plus one for
    # the final answer turn. The turn count itself is untouched, the
    # supervisor gets the same number of model turns as before.
    max_steps = 2 * budget["max_turns"] + min(budget["max_turns"], handoff_cap) + 1
    overrides = dict(budget_overrides or {})
    overrides["max_steps"] = max_steps

    final_content = ""
    error: str | None = None
    status = "failed"
    stream_finished = False
    try:
        # Input rail: the stream skips its own rail for a run row it
        # did not create, and this row is always created here first,
        # so the check lives here. A hit ends the run with zero model
        # spend, same as before.
        if guardrails.guardrail_config(supervisor).get("input_rail", True):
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

        result = await agent_runtime.run_agent(
            db, supervisor, input_text,
            session_id=session_id, user_id=user_id,
            existing_run=run,
            budget_overrides=overrides,
            store_memory=False,
            trigger_source=trigger_source,
            extra_tools=extra_tools,
            extra_system_messages=[
                ChatMessage(
                    role="system",
                    content=_supervisor_instructions(team, list(members.values())),
                ),
            ],
        )
        stream_finished = True
        final_content = result.get("output") or ""
        error = result.get("error")
        status = result.get("status") or "failed"
        # A parked supervisor run reports its real status: the stream
        # already finished the row as paused / awaiting_approval, so
        # the envelope must say the same instead of calling it failed.
        if status not in ("completed", "failed", "cancelled", "paused", "awaiting_approval"):
            status = "failed"
            error = error or f"supervisor run ended with status '{result.get('status')}'"
    except (BudgetExceededError, InputBlockedError, TeamRunError) as exc:
        error = str(exc)
        status = "failed"
    except Exception as exc:  # noqa: BLE001 - a team run failure is a failed run, never a crash
        logger.exception("team run failed: %s", exc)
        error = str(exc)
        status = "failed"

    # The stream already finished the run row and recorded telemetry
    # when it ran. Only a failure before the stream started (input
    # rail) still needs finishing here; never finish twice.
    if not stream_finished:
        run_store.finish_run(db, run, "failed", error_message=error)
        try:
            await agent_runtime._record_run_telemetry(db, run, supervisor, "failed", error)
        except Exception as exc:  # noqa: BLE001 - telemetry must not fail a run
            logger.warning("team run telemetry record failed: %s", exc)

    final_row = await run_store.get_run(db, str(run["id"])) or run
    usage = {
        "prompt_tokens": final_row.get("prompt_tokens") or 0,
        "completion_tokens": final_row.get("completion_tokens") or 0,
        "total_tokens": final_row.get("total_tokens") or 0,
        "cost_usd": final_row.get("cost_usd") or 0.0,
    }
    total_usage = {
        "prompt_tokens": usage["prompt_tokens"] + sum(c["usage"]["prompt_tokens"] for c in child_runs),
        "completion_tokens": usage["completion_tokens"] + sum(c["usage"]["completion_tokens"] for c in child_runs),
        "total_tokens": usage["total_tokens"] + sum(c["usage"]["total_tokens"] for c in child_runs),
        "cost_usd": round(usage["cost_usd"] + sum(c["usage"]["cost_usd"] for c in child_runs), 8),
    }
    return {
        "team_run_id": str(run["id"]),
        "run_id": str(run["id"]),
        "team_id": None if orchestrator_id else str(team["id"]),
        "orchestrator_run_id": str(run["id"]) if orchestrator_id else None,
        "orchestrator_id": orchestrator_id,
        "status": status,
        "output": final_content or None,
        "error": error,
        "handoffs": state["handoffs"],
        "max_handoffs": handoff_cap,
        "child_runs": child_runs,
        "usage": usage,
        "total_usage": total_usage,
    }
