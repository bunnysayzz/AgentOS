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

The guards that stop the failure modes from the research report:

- handoff cap in state: ``max_handoffs`` per run (team default 10).
  At the cap the supervisor gets one last no-tools call to synthesize
  from what it has, then the run ends.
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

import json
import logging
import time

from app.core.db import FirestoreDB, now_iso
from app.schemas.mcp import ChatMessage
from app.services import agent_runtime, agent_service, guardrails, run_store, secret_service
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


async def _load_team_agents(db: FirestoreDB, team: dict) -> tuple[dict, dict[str, dict]]:
    """Load the supervisor and member agents fresh. Fail fast on a missing one.

    The member name and delegate tool name are re-derived from the live
    agent at every run, not read from the stored team row: if an agent
    is renamed, the supervisor instructions and the tool names follow
    the new name with no team edit and no code change. The stored row
    keeps its names as a fallback for display only.
    """
    from app.services.agent_team_service import delegate_tool_name

    supervisor = await agent_service.get_agent_by_id(db, str(team["supervisor_agent_id"]))
    if supervisor is None or supervisor.get("deleted_at"):
        raise TeamRunError("supervisor agent not found or deleted")
    taken: set[str] = set()
    members: dict[str, dict] = {}
    for member in team.get("members") or []:
        agent = await agent_service.get_agent_by_id(db, str(member["agent_id"]))
        if agent is None or agent.get("deleted_at"):
            raise TeamRunError(f"member agent '{member.get('agent_name') or member.get('agent_id')}' not found or deleted")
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


async def team_run_trace(db: FirestoreDB, run: dict) -> dict:
    """Parent trace with each child run expanded, steps included."""
    return await _parent_run_trace(db, run)


async def orchestrator_run_trace(db: FirestoreDB, run: dict) -> dict:
    """Parent trace for an orchestrator run, child runs expanded."""
    return await _parent_run_trace(db, run)


async def _parent_run_trace(db: FirestoreDB, run: dict) -> dict:
    """Parent trace with each child run expanded, steps included."""
    steps = await run_store.list_steps(db, str(run["id"]))
    child_runs = []
    for child_id in run.get("child_run_ids") or []:
        child = await run_store.get_run(db, str(child_id))
        if child is None:
            continue
        child_steps = await run_store.list_steps(db, str(child["id"]))
        child_runs.append(run_store.public_run(child, child_steps))
    return run_store.public_run(run, steps, child_runs=child_runs)


async def run_team(
    db: FirestoreDB,
    team: dict,
    input_text: str,
    session_id: str | None = None,
    user_id: str | None = None,
    budget_overrides: dict | None = None,
    max_handoffs: int | None = None,
    existing_run: dict | None = None,
    trigger_source: str | None = None,
    orchestrator_id: str | None = None,
) -> dict:
    """Run a team to completion and return the team envelope.

    Returns {team_run_id, run_id, team_id, status, output, error,
    handoffs, max_handoffs, child_runs, usage, total_usage}. The parent
    run row + steps and every child run row are already persisted.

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
    started_mono = time.monotonic()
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
            trigger_source=trigger_source,
        )
    run["status"] = "running"
    run["started_at"] = now_iso()
    run_store.save_run(db, run)

    child_runs: list[dict] = []
    handoffs = 0
    completed_members: set[str] = set()
    failed_retries: dict[str, int] = {}
    last_member: str | None = None
    last_outcome_ok: bool | None = None
    final_content = ""
    error: str | None = None

    try:
        # Input rail, same as a single-agent run: a hit ends the run
        # with zero model spend.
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

        messages: list[ChatMessage] = []
        if supervisor.get("system_prompt"):
            system = await secret_service.resolve_secret_refs(
                db, supervisor.get("workspace_id"), supervisor["system_prompt"]
            )
            messages.append(ChatMessage(role="system", content=system))
        messages.append(ChatMessage(
            role="system",
            content=_supervisor_instructions(team, list(members.values())),
        ))
        messages.append(ChatMessage(role="user", content=input_text))
        tool_schemas = [_delegate_schema(m) for m in members.values()]

        for _turn in range(budget["max_turns"]):
            agent_runtime._check_budget(budget, run, started_mono)
            guardrails.check_reservation(
                db, supervisor.get("workspace_id"), budget,
                run.get("cost_usd") or 0.0,
                supervisor.get("model_name") or "gpt-4o",
                messages, supervisor.get("max_tokens"),
                agent_id=str(supervisor["id"]),
                user_id=run.get("user_id"),
            )
            model_started = time.monotonic()
            raw = await agent_runtime._call_model(
                db, supervisor, messages, tool_schemas, execution_id=None,
                user_id=run.get("user_id"), run=run,
            )
            run["_provider"] = raw.get("provider") or run.get("_provider")
            run["_model"] = raw.get("model") or run.get("_model")
            usage = raw.get("usage") or {}
            message = raw.get("message") or {}
            content = message.get("content") or ""
            tool_calls = message.get("tool_calls") or []
            await run_store.add_step(db, run, {
                "kind": "model",
                "name": "supervisor turn",
                "status": "completed",
                "model": run.get("_model"),
                "provider": run.get("_provider"),
                "input": f"{len(messages)} messages",
                "output": content,
                "duration_ms": int((time.monotonic() - model_started) * 1000),
                "prompt_tokens": usage.get("prompt_tokens") or 0,
                "completion_tokens": usage.get("completion_tokens") or 0,
                "cost_usd": raw.get("cost_usd") or 0.0,
            })
            if agent_runtime._is_all_providers_error(content):
                raise TeamRunError(content[:200])
            if not tool_calls:
                final_content = content
                break

            messages.append(ChatMessage(role="assistant", content=content, tool_calls=tool_calls))
            for tc in tool_calls:
                fn = tc.get("function") or {}
                fn_name = fn.get("name") or ""
                tc_id = tc.get("id") or ""
                try:
                    args = json.loads(fn.get("arguments") or "{}") or {}
                except Exception:
                    args = {}
                if not isinstance(args, dict):
                    args = {"input": args}
                task = str(args.get("task") or "").strip()

                member = members.get(fn_name)
                tool_result: dict
                if member is None:
                    tool_result = {"ok": False, "error": f"Unknown member tool '{fn_name}'. Use one of: " + ", ".join(members)}
                elif not task:
                    tool_result = {"ok": False, "error": f"{fn_name} needs a task. Pass a short, self-contained task."}
                elif fn_name in completed_members:
                    tool_result = {
                        "ok": False,
                        "error": (
                            f"{member['agent_name']} already finished its task. "
                            "Never return a task to a previous agent: pick another member or write the final answer."
                        ),
                    }
                elif (
                    fn_name == last_member and last_outcome_ok is False
                    and failed_retries.get(fn_name, 0) >= max_retries
                ):
                    tool_result = {
                        "ok": False,
                        "error": (
                            f"{member['agent_name']} already failed and was retried. "
                            "Pick another member or report the failure in your final answer."
                        ),
                    }
                elif handoffs >= handoff_cap:
                    tool_result = {
                        "ok": False,
                        "error": (
                            f"Handoff cap reached ({handoff_cap}). No more delegations: "
                            "write the final answer from the results so far."
                        ),
                    }
                else:
                    # Delegating to the member that just failed is the
                    # one retry that member gets. The failure itself is
                    # not a retry: counting it would use up the retry
                    # before it ever runs.
                    if fn_name == last_member and last_outcome_ok is False:
                        failed_retries[fn_name] = failed_retries.get(fn_name, 0) + 1
                    handoffs += 1
                    delegated_at = time.monotonic()
                    worker_input = (
                        f"Task from your supervisor ({team.get('name')}): {task}\n\n"
                        f"Original request: {input_text[:TASK_CONTEXT_CHARS]}\n\n"
                        "Reply with only the result of this task."
                    )
                    result = await agent_runtime.run_agent(
                        db, member["agent"], worker_input,
                        session_id=str(run["session_id"]),
                        user_id=user_id, store_memory=False,
                        trigger_source=trigger_source,
                    )
                    child_id = result.get("run_id")
                    child_row = await run_store.get_run(db, str(child_id)) if child_id else None
                    if child_row is not None:
                        child_row["parent_run_id"] = str(run["id"])
                        if orchestrator_id:
                            child_row["orchestrator_id"] = orchestrator_id
                            child_row["team_id"] = None
                        else:
                            child_row["team_id"] = str(team["id"])
                        run_store.save_run(db, child_row)
                        run["child_run_ids"] = list(run.get("child_run_ids") or []) + [str(child_id)]
                        run["child_tokens"] = (run.get("child_tokens") or 0) + (child_row.get("total_tokens") or 0)
                        run["child_cost_usd"] = round(
                            (run.get("child_cost_usd") or 0.0) + (child_row.get("cost_usd") or 0.0), 6,
                        )
                        run_store.save_run(db, run)
                    summary = _child_summary({
                        **result,
                        "agent_id": member["agent_id"],
                        "agent_name": member["agent_name"],
                    })
                    summary["role"] = member["role"]
                    child_runs.append(summary)
                    ok = result.get("status") == "completed"
                    last_member = fn_name
                    last_outcome_ok = ok
                    if ok:
                        completed_members.add(fn_name)
                    await run_store.add_step(db, run, {
                        "kind": "handoff",
                        "name": f"delegate to {member['agent_name']}",
                        "status": "completed" if ok else "failed",
                        "tool_name": fn_name,
                        "tool_args": {"task": task},
                        "input": task,
                        "output": (
                            (result.get("output") or "")[:WORKER_RESULT_CHARS]
                            if ok else (result.get("error") or "sub-agent run failed")
                        ),
                        "duration_ms": int((time.monotonic() - delegated_at) * 1000),
                        "error_message": None if ok else str(result.get("error") or "sub-agent run failed"),
                    })
                    if ok:
                        tool_result = {
                            "ok": True,
                            "agent": member["agent_name"],
                            "role": member["role"],
                            "run_id": child_id,
                            "output": (result.get("output") or "")[:WORKER_RESULT_CHARS],
                            "usage": summary["usage"],
                        }
                    else:
                        tool_result = {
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
                messages.append(ChatMessage(
                    role="tool",
                    content=json.dumps(tool_result, default=str),
                    tool_call_id=tc_id,
                ))
                run_store.checkpoint_run(db, run, [m.model_dump() for m in messages])
        else:
            # Supervisor used all its turns without a final answer.
            # One last no-tools call to synthesize from the results so
            # far, then the run ends either way.
            messages.append(ChatMessage(
                role="user",
                content=(
                    "You have used your turns. Write your final answer now "
                    "from the member results so far. Do not delegate again."
                ),
            ))
            raw = await agent_runtime._call_model(
                db, supervisor, messages, None, execution_id=None,
                user_id=run.get("user_id"), run=run,
            )
            usage = raw.get("usage") or {}
            final_content = (raw.get("message") or {}).get("content") or ""
            await run_store.add_step(db, run, {
                "kind": "model",
                "name": "supervisor final answer",
                "status": "completed",
                "model": raw.get("model"),
                "provider": raw.get("provider"),
                "input": f"{len(messages)} messages",
                "output": final_content,
                "prompt_tokens": usage.get("prompt_tokens") or 0,
                "completion_tokens": usage.get("completion_tokens") or 0,
                "cost_usd": raw.get("cost_usd") or 0.0,
            })
            if not final_content:
                raise TeamRunError("supervisor hit the max turns without a final answer")

        if not final_content:
            raise TeamRunError("supervisor gave no final answer")
    except (BudgetExceededError, InputBlockedError, TeamRunError) as exc:
        error = str(exc)
    except Exception as exc:  # noqa: BLE001 - a team run failure is a failed run, never a crash
        logger.exception("team run failed: %s", exc)
        error = str(exc)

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
    status = "failed" if error else "completed"
    run_store.finish_run(db, run, status, output=final_content or None, error_message=error)
    try:
        await agent_runtime._record_run_telemetry(db, run, supervisor, status, error)
    except Exception as exc:  # noqa: BLE001 - telemetry must not fail a run
        logger.warning("team run telemetry record failed: %s", exc)
    return {
        "team_run_id": str(run["id"]),
        "run_id": str(run["id"]),
        "team_id": None if orchestrator_id else str(team["id"]),
        "orchestrator_run_id": str(run["id"]) if orchestrator_id else None,
        "orchestrator_id": orchestrator_id,
        "status": status,
        "output": final_content or None,
        "error": error,
        "handoffs": handoffs,
        "max_handoffs": handoff_cap,
        "child_runs": child_runs,
        "usage": usage,
        "total_usage": total_usage,
    }
