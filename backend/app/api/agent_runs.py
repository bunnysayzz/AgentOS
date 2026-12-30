"""Internal agent run routes.

The frontend's own same-origin transport for running an agent and
tracing what happened. REST is internal only: outside callers run
agents over GraphQL (runAgent) or MCP (run_agent) with an API key,
or fire a webhook trigger. Shape copied from Agno
``agno/os/router.py`` and the Agent Protocol:

- POST .../runs starts a run: sync (block, one JSON), stream (SSE) or
  background (202 + run_id, poll or webhook for machines).
- GET .../runs/{run_id} returns the full trace: every step in order,
  tokens, cost, final output or error.
- GET .../runs/{run_id}/stream re-attaches to a run's event stream.
- POST .../runs/{run_id}/cancel and .../continue control a run.
- GET .../runs lists runs with session/status/date filters.

Auth is the signed-in session (Bearer), same-origin, like every
internal REST route. API keys are refused here. Every call is scoped to the workspace
and the agent. This router and the old execute/start routes are driven
by the same runner and the same run store, never a second code path.
"""

import asyncio
import json
import logging
from datetime import datetime
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.api.deps import get_current_user, get_current_user_or_guest, is_guest_user
from app.api.workspaces import workspace_access
from app.core.database import get_db
from app.core.db import AnyDB
from app.core.enums import MembershipRole
from app.core.rows import UserRow, WorkspaceRow
from app.services import (
    agent_runtime,
    agent_service,
    budget_service,
    eval_service,
    outbound_webhooks,
    run_queue,
    run_store,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/workspaces/{workspace_id}/agents/{agent_id}/runs",
    tags=["Agent Runs"],
)

# Workspace-scoped run verdicts: team, orchestrator and playground
# run lists do not carry an agent id, so outcome marking also lives
# here, scoped by the run row's own workspace.
workspace_runs_router = APIRouter(
    prefix="/workspaces/{workspace_id}/runs",
    tags=["Agent Runs"],
)

# sse-starlette is not a dependency; stream with plain StreamingResponse.
_SSE_EVENT_NAMES = {
    "run_started": "RunStarted",
    "model_delta": "ModelDelta",
    "tool_call_started": "ToolCallStarted",
    "tool_call_completed": "ToolCallCompleted",
    "run_completed": "RunCompleted",
    "run_failed": "RunFailed",
    "run_paused": "RunPaused",
}


class RunCreate(BaseModel):
    """Start a run. One shape for every mode."""

    input: str = Field(..., min_length=1, max_length=20000)
    session_id: str | None = Field(None, max_length=128)
    user_id: str | None = Field(None, max_length=128)
    mode: str = Field("sync", pattern="^(sync|stream|background)$")
    webhook_url: str | None = Field(None, max_length=2048)
    max_turns: int | None = Field(None, ge=1, le=25)
    max_tokens_total: int | None = Field(None, ge=1)
    max_cost_usd: float | None = Field(None, ge=0)
    # How this run was started. The UI and the scheduler set it; an
    # external caller passes "api" so its runs show up as API runs in
    # the trace list. Anything else falls back to "manual".
    trigger_source: str | None = Field(None, max_length=32)


class ContinueRun(BaseModel):
    """Resume a paused run, or decide on a pending tool approval.

    ``decision`` is only needed when the run is parked at an approval
    gate (status awaiting_approval): approve runs the tool as asked,
    edit runs it with ``edited_args``, reject sends the rejection back
    to the model as a tool result instead of running it. A plain paused
    run resumes with no decision. Awaiting-approval with no decision
    is a 400: a bare continue must never silently approve a write.
    """

    decision: str | None = Field(None, pattern="^(approve|reject|edit)$")
    edited_args: dict | None = None
    note: str | None = Field(None, max_length=1000)
    # Which park this decision is for. Optional for old clients; when
    # sent, a mismatch with the run's current pending approval
    # executes nothing, so a stale click cannot approve a later park.
    approval_id: str | None = Field(None, max_length=128)


async def _get_agent_or_404(db: AnyDB, workspace: dict, agent_id: UUID) -> dict:
    agent = await agent_service.get_agent_by_id(db, str(agent_id))
    if agent is None or str(agent.get("workspace_id") or "") != str(workspace.id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found")
    return agent


async def _get_run_or_404(db: AnyDB, agent: dict, run_id: UUID) -> dict:
    run = await run_store.get_run(db, str(run_id))
    if run is None or str(run.get("agent_id") or "") != str(agent["id"]):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found")
    return run


def _budget_overrides(body: RunCreate) -> dict:
    overrides: dict = {}
    if body.max_turns is not None:
        overrides["max_turns"] = body.max_turns
    if body.max_tokens_total is not None:
        overrides["max_tokens_total"] = body.max_tokens_total
    if body.max_cost_usd is not None:
        overrides["max_cost_usd"] = body.max_cost_usd
    return overrides


def _envelope(result: dict) -> dict:
    return {
        "run_id": result.get("run_id"),
        "session_id": result.get("session_id"),
        "status": result.get("status"),
        "output": result.get("output"),
        "partial": bool(result.get("partial")),
        "landing": result.get("landing"),
        "error": result.get("error"),
        "tool_calls": result.get("tool_calls") or [],
        "artifact_id": result.get("artifact_id"),
        "usage": result.get("usage") or {},
        "duration_ms": result.get("duration_ms"),
        "provider": result.get("provider") or "",
        "model": result.get("model") or "",
        "pending_approval": result.get("pending_approval"),
    }


async def _post_webhook(url: str, payload: dict) -> None:
    """POST the run result to the caller's webhook URL. Best-effort.

    The URL is caller-supplied, so it goes through the SSRF guard
    and the connection is pinned to the checked IP, same as
    subscription deliveries.
    """
    from app.services.ssrf_guard import pinned_target

    try:
        target = pinned_target(url)
        async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
            await client.post(
                target.url, json=payload,
                headers=target.headers or None,
                extensions=target.extensions or None,
            )
    except Exception as exc:  # noqa: BLE001 - a dead webhook never fails the run
        logger.warning("run webhook POST to %s failed: %s", url, exc)


async def _notify_run_finished(db: AnyDB, agent: dict, result: dict) -> None:
    """Fan a finished run out to webhook subscriptions and re-check budget.

    Best-effort: a dead subscriber never fails the run. The budget
    check is the spend-path alert trigger: spend changed when the run
    spent, so a crossed threshold alerts here, not only on a Budget
    page view.
    """
    workspace_id = agent.get("workspace_id")
    if not workspace_id:
        return
    status = result.get("status")
    event = outbound_webhooks.run_event_for_status(status)
    try:
        await outbound_webhooks.notify_run_finished(
            db, str(workspace_id), event, dict(result, agent_id=str(agent.get("id") or "")),
        )
    except Exception as exc:  # noqa: BLE001 - a dead subscriber never fails the run
        logger.warning("run event dispatch failed: %s", exc)
    try:
        await budget_service.check_budget_and_notify(db, str(workspace_id))
    except Exception:  # noqa: BLE001 - the budget check never fails the run
        pass
    # Batch 15 (#502): alert rules re-check on the same spend path,
    # and online eval sampling scores in the background so the run
    # response never waits on a judge. Both best-effort.
    from app.services import quality_service

    try:
        await quality_service.evaluate_alert_rules(db, str(workspace_id))
    except Exception:  # noqa: BLE001 - alerts never fail the run
        pass
    try:
        run_row = await run_store.get_run(db, str(result.get("run_id") or ""))
        if run_row is not None:
            asyncio.create_task(
                quality_service.maybe_score_online_eval(
                    db, str(workspace_id), run_row
                )
            )
    except Exception:  # noqa: BLE001 - sampling never fails the run
        pass


async def _run_background(
    db: AnyDB, agent: dict, run: dict, body: RunCreate, user_id: str | None
) -> None:
    """Background-mode worker: run to completion, then notify the webhook."""
    try:
        result = await agent_runtime.run_agent(
            db, agent, body.input,
            session_id=run.get("session_id"),
            user_id=user_id,
            existing_run=run,
            budget_overrides=_budget_overrides(body),
            trigger_source=body.trigger_source,
        )
    except Exception as exc:  # noqa: BLE001 - background failures are recorded, not raised
        logger.exception("background run %s failed: %s", run.get("id"), exc)
        result = {"run_id": str(run["id"]), "status": "failed", "error": str(exc)}
    if body.webhook_url:
        await _post_webhook(body.webhook_url, _envelope(result))
    await _notify_run_finished(db, agent, result)


# ─── Create a run ───────────────────────────────────────────────


@router.post("", status_code=status.HTTP_200_OK)
async def create_run(
    body: RunCreate,
    agent_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """Start an agent run: sync, stream, or background."""
    agent = await _get_agent_or_404(db, workspace, agent_id)
    status_error = agent_service.agent_status_error(agent)
    if status_error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=status_error)
    user_id = body.user_id or str(current_user.get("id") or "")

    if body.mode == "background":
        run = await run_store.create_run(
            db, agent, body.input,
            session_id=body.session_id, user_id=user_id,
            mode="background", webhook_url=body.webhook_url,
            trigger_source=body.trigger_source,
        )
        from app.services.execution_engine import schedule

        schedule(db, lambda: _run_background(db, agent, run, body, user_id), job=run_queue.descriptor("agent_run", run["id"], agent.get("workspace_id"), run_queue.run_payload(body, user_id)))
        return {
            "run_id": str(run["id"]),
            "session_id": run.get("session_id"),
            "status": "pending",
        }

    if body.mode == "stream":
        async def _event_source():
            last_terminal = None
            run_id = None
            notified = False
            try:
                async for event in agent_runtime.run_agent_stream(
                    db, agent, body.input,
                    session_id=body.session_id, user_id=user_id,
                    budget_overrides=_budget_overrides(body),
                    trigger_source=body.trigger_source,
                    stream_deltas=True,
                ):
                    if event.get("run_id"):
                        run_id = event.get("run_id")
                    if event.get("type") in ("run_completed", "run_failed", "run_paused"):
                        last_terminal = event
                    name = _SSE_EVENT_NAMES.get(event.get("type") or "", "RunFailed")
                    payload = json.dumps(event, default=str)
                    yield f"event: {name}\ndata: {payload}\n\n"
                if last_terminal is not None:
                    await _notify_run_finished(db, agent, last_terminal)
                    notified = True
            finally:
                # Client went away mid-stream (cancel or close): the
                # generator already finished the row as cancelled with
                # a telemetry event. Fan the webhook out too when the
                # normal path above never got to notify. Best-effort:
                # cleanup never raises out of the stream.
                if not notified and run_id is not None:
                    try:
                        fresh = await run_store.get_run(db, str(run_id))
                        if fresh is not None and fresh.get("status") == "cancelled":
                            await _notify_run_finished(db, agent, {
                                "run_id": str(run_id),
                                "status": "cancelled",
                                "error": fresh.get("error_message"),
                                "usage": {
                                    "prompt_tokens": fresh.get("prompt_tokens") or 0,
                                    "completion_tokens": fresh.get("completion_tokens") or 0,
                                    "total_tokens": fresh.get("total_tokens") or 0,
                                    "cost_usd": fresh.get("cost_usd") or 0.0,
                                    "duration_ms": fresh.get("duration_ms"),
                                },
                            })
                    except BaseException:  # noqa: BLE001 - disconnect notify never fails the run
                        pass

        return StreamingResponse(
            _event_source(), media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    result = await agent_runtime.run_agent(
        db, agent, body.input,
        session_id=body.session_id, user_id=user_id,
        budget_overrides=_budget_overrides(body),
        trigger_source=body.trigger_source,
    )
    await _notify_run_finished(db, agent, result)
    return _envelope(result)


# ─── List runs ──────────────────────────────────────────────────


@router.get("")
async def list_runs(
    agent_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    current_user: UserRow = Depends(get_current_user_or_guest),
    session_id: str | None = Query(None),
    status_filter: str | None = Query(None, alias="status"),
    trigger_source: str | None = Query(None, description="manual, api, schedule, webhook"),
    since: str | None = Query(None, description="ISO date, e.g. 2026-12-01"),
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=100),
    db: AnyDB = Depends(get_db),
):
    """List runs for an agent, newest first, with filters."""
    agent = await _get_agent_or_404(db, workspace, agent_id)
    since_iso = None
    if since:
        try:
            since_iso = datetime.fromisoformat(since.replace("Z", "+00:00")).isoformat()
        except ValueError:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="since must be an ISO date")
    runs, total = await run_store.list_runs(
        db, agent_id=str(agent["id"]),
        session_id=session_id, status=status_filter,
        since_iso=since_iso, page=page, page_size=page_size,
        trigger_source=trigger_source,
    )
    return {
        "runs": [run_store.public_run(r, redact_content=is_guest_user(current_user)) for r in runs],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


# ─── Get one run (full trace) ───────────────────────────────────


@router.get("/{run_id}")
async def get_run(
    run_id: UUID,
    agent_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    current_user: UserRow = Depends(get_current_user_or_guest),
    db: AnyDB = Depends(get_db),
):
    """The full trace for a run: every step in order, tokens, cost, output."""
    agent = await _get_agent_or_404(db, workspace, agent_id)
    run = await _get_run_or_404(db, agent, run_id)
    steps = await run_store.list_steps(db, str(run["id"]))
    return run_store.public_run(run, steps, db=db, redact_content=is_guest_user(current_user))


# ─── Re-attach to a run's stream ────────────────────────────────


@router.get("/{run_id}/stream")
async def stream_run(
    run_id: UUID,
    agent_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    current_user: UserRow = Depends(get_current_user_or_guest),
    db: AnyDB = Depends(get_db),
):
    """Replay a run's stored steps as SSE, then wait for it to finish.

    A finished run replays its trace and ends with RunCompleted or
    RunFailed. A live run replays what happened so far and then waits
    up to 60 seconds for new steps before the stream ends; the client
    can re-attach to catch the rest.
    """
    agent = await _get_agent_or_404(db, workspace, agent_id)
    run = await _get_run_or_404(db, agent, run_id)
    # Guests replay status and usage only, never another visitor's
    # model output, tool payloads or error text.
    guest = is_guest_user(current_user)

    async def _event_source():
        seen = 0
        deadline = asyncio.get_event_loop().time() + 60
        while True:
            fresh = await run_store.get_run(db, str(run["id"]))
            steps = await run_store.list_steps(db, str(run["id"]))
            if not seen:
                yield "event: RunStarted\ndata: " + json.dumps({
                    "type": "run_started", "run_id": str(run["id"]),
                    "session_id": None if guest else fresh.get("session_id"),
                    "agent_id": str(agent["id"]), "status": fresh.get("status"),
                }, default=str) + "\n\n"
            for step in steps[seen:]:
                if step.get("kind") == "model":
                    name, payload = "ModelDelta", {
                        "type": "model_delta", "run_id": str(run["id"]),
                        "content": "" if guest else (step.get("output") or ""),
                        "model": step.get("model"),
                        "usage": {
                            "prompt_tokens": step.get("prompt_tokens") or 0,
                            "completion_tokens": step.get("completion_tokens") or 0,
                            "cost_usd": step.get("cost_usd") or 0.0,
                        },
                    }
                else:
                    ok = step.get("status") == "completed"
                    name, payload = ("ToolCallCompleted", {
                        "type": "tool_call_completed", "run_id": str(run["id"]),
                        "tool": step.get("tool_name"), "ok": ok,
                        "attempts": step.get("attempts") or 1,
                        "output": None if guest else step.get("output"),
                    })
                yield f"event: {name}\ndata: {json.dumps(payload, default=str)}\n\n"
            seen = len(steps)
            status = (fresh or {}).get("status")
            if status in ("completed", "failed", "cancelled", "paused", "awaiting_approval"):
                if status in ("paused", "awaiting_approval"):
                    name, event_type = "RunPaused", "run_paused"
                else:
                    name = "RunCompleted" if status == "completed" else "RunFailed"
                    event_type = "run_completed" if status == "completed" else "run_failed"
                yield f"event: {name}\ndata: " + json.dumps({
                    "type": event_type,
                    "run_id": str(run["id"]),
                    "session_id": None if guest else fresh.get("session_id"),
                    "status": status,
                    "output": None if guest else fresh.get("output"),
                    "error": None if guest else fresh.get("error_message"),
                    "pending_approval": None if guest else fresh.get("pending_approval"),
                    "usage": {
                        "prompt_tokens": fresh.get("prompt_tokens") or 0,
                        "completion_tokens": fresh.get("completion_tokens") or 0,
                        "total_tokens": fresh.get("total_tokens") or 0,
                        "cost_usd": fresh.get("cost_usd") or 0.0,
                        "duration_ms": fresh.get("duration_ms"),
                    },
                }, default=str) + "\n\n"
                return
            if asyncio.get_event_loop().time() >= deadline:
                return
            await asyncio.sleep(1)

    return StreamingResponse(_event_source(), media_type="text/event-stream")


# ─── Outcome verdict ────────────────────────────────────────────


class RunOutcome(BaseModel):
    outcome: str | None = Field(None, pattern="^(accepted|rejected)$")
    # Why: the human feedback signal behind the verdict (#472).
    # Clearing the verdict clears the note with it.
    note: str | None = Field(None, max_length=500)


@router.post("/{run_id}/outcome")
async def set_run_outcome(
    run_id: UUID,
    agent_id: UUID,
    body: RunOutcome,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """Mark a finished run accepted or rejected, or clear the mark.

    This is the denominator of cost per accepted outcome, so only a
    completed run can carry a verdict and the mark records who set
    it and when. Clearing returns the run to unmarked.
    """
    from app.core.db import now_iso

    agent = await _get_agent_or_404(db, workspace, agent_id)
    run = await _get_run_or_404(db, agent, run_id)
    if body.outcome is not None and run.get("status") != "completed":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only a completed run can be marked accepted or rejected",
        )
    run["outcome"] = body.outcome
    run["outcome_note"] = (body.note or "").strip() or None if body.outcome else None
    run["outcome_at"] = now_iso() if body.outcome else None
    run["outcome_by"] = (
        str(current_user.get("id") or "") if body.outcome else None
    )
    run_store.save_run(db, run)
    return run_store.public_run(run)


@workspace_runs_router.post("/{run_id}/outcome")
async def set_workspace_run_outcome(
    run_id: UUID,
    body: RunOutcome,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """Workspace-scoped twin of the agent run outcome endpoint.

    Same rules: completed runs only, verdict records who and when,
    clearing returns the run to unmarked. A run from another
    workspace reads as not found.
    """
    from app.core.db import now_iso

    run = await run_store.get_run(db, str(run_id))
    if run is None or str(run.get("workspace_id") or "") != str(workspace.id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found")
    if body.outcome is not None and run.get("status") != "completed":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only a completed run can be marked accepted or rejected",
        )
    run["outcome"] = body.outcome
    run["outcome_note"] = (body.note or "").strip() or None if body.outcome else None
    run["outcome_at"] = now_iso() if body.outcome else None
    run["outcome_by"] = (
        str(current_user.get("id") or "") if body.outcome else None
    )
    run_store.save_run(db, run)
    return run_store.public_run(run)


# ─── Cancel / continue ──────────────────────────────────────────


@router.post("/{run_id}/cancel")
async def cancel_run(
    run_id: UUID,
    agent_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    """Cancel a run. A pending run is cancelled at once; a running run is
    flagged and stops before its next LLM call; a paused or
    approval-parked run is cancelled at once too, instead of sitting
    parked forever with the flag set and nobody to consume it. The
    endpoint reports what happened: a run cancelled at once comes back
    with status cancelled, and its webhook goes out as run.cancelled."""
    agent = await _get_agent_or_404(db, workspace, agent_id)
    run = await _get_run_or_404(db, agent, run_id)
    try:
        outcome = await agent_runtime.request_run_cancel(db, run, agent)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    if outcome == "cancelled":
        await _notify_run_finished(db, agent, run_store.public_run(run))
    return run_store.public_run(run)


@router.post("/{run_id}/continue")
async def continue_run_endpoint(
    run_id: UUID,
    agent_id: UUID,
    body: ContinueRun | None = None,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """Resume a paused run (or an approval-parked run) from its checkpoint.

    This is the hook approval pauses resume through: the run picks up
    from the checkpointed message list instead of starting over. An
    approval-parked run needs an explicit decision in the body; a
    plain paused run resumes with an empty body.
    """
    from app.core.db import now_iso

    agent = await _get_agent_or_404(db, workspace, agent_id)
    run = await _get_run_or_404(db, agent, run_id)
    if run.get("status") == "awaiting_approval" and (body is None or body.decision is None):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Run is waiting for an approval decision: send {decision: approve|reject|edit}.",
        )
    decision = None
    if body is not None and body.decision is not None:
        from app.services import approval_service, audit_service

        decider_id = str(current_user.get("id") or "")
        allowed, solo_fallback, reason = approval_service.check_decider(
            db, str(workspace.id), run.get("user_id"), decider_id
        )
        if not allowed:
            audit_service.record_security_event(
                db, "approval.self_approve_blocked",
                user_id=decider_id, workspace_id=str(workspace.id),
                resource_type="agent_run", resource_id=str(run.get("id") or ""),
                details={"decision": body.decision},
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail=reason
            )
        audit_service.record_security_event(
            db, f"approval.{body.decision}",
            user_id=decider_id, workspace_id=str(workspace.id),
            resource_type="agent_run", resource_id=str(run.get("id") or ""),
            details={
                "requester_id": str(run.get("user_id") or "") or None,
                "solo_fallback": solo_fallback,
            },
        )
        decision = {
            "decision": body.decision,
            "edited_args": body.edited_args,
            "approval_id": body.approval_id,
            "note": body.note,
            "decided_by": decider_id,
            "decided_at": now_iso(),
            "solo_fallback": solo_fallback,
        }
    result = await agent_runtime.continue_run(
        db, run, agent, user_id=str(current_user.get("id") or ""),
        decision=decision,
    )
    return _envelope(result)


class ReplayRun(BaseModel):
    mode: str = Field("background", pattern="^(sync|background)$")


class MakeTestCase(BaseModel):
    suite_id: str | None = None
    # Edited prefill from the trace to dataset dialog (#502). None
    # keeps the run input; secrets are stripped either way.
    input: str | None = Field(None, max_length=20000)
    # Only set when the run output is confirmed correct. A failed
    # run becomes a case with trajectory expectations, not fake
    # ground truth copied from its own bad answer.
    expected_output: str | None = None


@router.post("/{run_id}/replay")
async def replay_run(
    run_id: UUID,
    body: ReplayRun,
    agent_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """Replay a finished run: same agent, same input, new run row.

    The new row carries replay_of so the trace shows the lineage.
    Tool side effects run again for real, so replay is Member+ and
    never automatic. Background by default: a replay can be long.
    """
    agent = await _get_agent_or_404(db, workspace, agent_id)
    original = await _get_run_or_404(db, agent, run_id)
    if original.get("status") in ("running", "pending"):
        raise HTTPException(status_code=400, detail="Run is still in progress")
    status_error = agent_service.agent_status_error(agent)
    if status_error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=status_error)
    user_id = str(current_user.get("id") or "")
    replay_body = RunCreate(
        input=str(original.get("input") or ""),
        session_id=original.get("session_id"),
        mode=body.mode,
        trigger_source="replay",
    )
    if body.mode == "background":
        run = await run_store.create_run(
            db, agent, replay_body.input,
            session_id=replay_body.session_id, user_id=user_id,
            mode="background", trigger_source="replay",
        )
        run["replay_of"] = str(original["id"])
        run_store.save_run(db, run)
        from app.services.execution_engine import schedule

        schedule(db, lambda: _run_background(db, agent, run, replay_body, user_id), job=run_queue.descriptor("agent_run", run["id"], agent.get("workspace_id"), run_queue.run_payload(replay_body, user_id)))
        return {"run_id": str(run["id"]), "replay_of": str(original["id"]), "status": "pending"}
    result = await agent_runtime.run_agent(
        db, agent, replay_body.input,
        session_id=replay_body.session_id, user_id=user_id,
        trigger_source="replay",
    )
    if result.get("run_id"):
        row = await run_store.get_run(db, str(result["run_id"]))
        if row is not None:
            row["replay_of"] = str(original["id"])
            run_store.save_run(db, row)
    await _notify_run_finished(db, agent, result)
    return {**_envelope(result), "replay_of": str(original["id"])}


class ForkRun(BaseModel):
    from_step: int = Field(..., ge=0)
    # Optional edited instruction appended as a user message at the
    # fork point: the LangGraph update_state shape, change the past
    # and take a different branch. Original run stays untouched.
    instruction: str | None = Field(None, max_length=20000)
    mode: str = Field("background", pattern="^(sync|background)$")


@router.post("/{run_id}/fork")
async def fork_run(
    run_id: UUID,
    body: ForkRun,
    agent_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """Fork a run from one of its steps: new run, same context up to
    that step, then the model continues from there.

    The snapshot is the exact message list checkpointed after that
    step. Runs from before per-step checkpoints only carry the
    latest checkpoint, so forking them from an older step is a clear
    400, never a silently wrong state. Tool side effects after the
    fork point run again for real, so fork is Member+ like replay.
    """
    import copy

    agent = await _get_agent_or_404(db, workspace, agent_id)
    original = await _get_run_or_404(db, agent, run_id)
    if original.get("status") in ("running", "pending"):
        raise HTTPException(status_code=400, detail="Run is still in progress")
    status_error = agent_service.agent_status_error(agent)
    if status_error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=status_error)
    snapshots = original.get("step_checkpoints") or {}
    messages = snapshots.get(str(body.from_step))
    if messages is None:
        latest = original.get("checkpoint") or {}
        if latest.get("messages") and int(latest.get("step_count") or 0) == body.from_step:
            messages = latest["messages"]
    if not messages:
        available = sorted(int(k) for k in snapshots if str(k).isdigit())
        raise HTTPException(
            status_code=400,
            detail=(
                f"No checkpoint for step {body.from_step} on this run. "
                + (f"Forkable steps: {available}. " if available else
                   "This run predates per-step checkpoints. ")
                + "Replay the whole run instead."
            ),
        )
    messages = copy.deepcopy(messages)
    # A snapshot taken at an approval pause ends with an assistant
    # tool call that never got a result. Providers reject that shape,
    # so drop the dangling call and let the model decide again.
    if messages and messages[-1].get("role") == "assistant" and messages[-1].get("tool_calls"):
        messages = messages[:-1]
    if body.instruction:
        messages.append({"role": "user", "content": body.instruction})
    user_id = str(current_user.get("id") or "")
    run = await run_store.create_run(
        db, agent, str(original.get("input") or ""),
        session_id=original.get("session_id"), user_id=user_id,
        mode=body.mode, trigger_source="fork",
    )
    run["forked_from"] = {
        "run_id": str(original["id"]),
        "from_step": body.from_step,
        "instruction": body.instruction,
    }
    run["untrusted_content"] = original.get("untrusted_content")
    run["checkpoint"] = {
        "messages": messages,
        "step_count": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "cost_usd": 0.0,
    }
    run["status"] = "paused"
    run_store.save_run(db, run)
    if body.mode == "background":
        from app.services.execution_engine import schedule

        fork_body = RunCreate(
            input=str(original.get("input") or ""),
            session_id=original.get("session_id"),
            mode="background",
            trigger_source="fork",
        )
        schedule(db, lambda: _run_background(db, agent, run, fork_body, user_id), job=run_queue.descriptor("agent_run", run["id"], agent.get("workspace_id"), run_queue.run_payload(fork_body, user_id)))
        return {
            "run_id": str(run["id"]),
            "forked_from": run["forked_from"],
            "status": "pending",
        }
    result = await agent_runtime.continue_run(db, run, agent, user_id=user_id)
    await _notify_run_finished(db, agent, result)
    return {**_envelope(result), "forked_from": run["forked_from"]}


@router.post("/{run_id}/make-test-case")
async def make_test_case(
    run_id: UUID,
    body: MakeTestCase,
    agent_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    """Failure-to-test: save this run as a permanent eval case.

    Captures input plus the successful tool trajectory. Lands in the
    workspace Regression from runs suite unless a suite is named.
    """
    agent = await _get_agent_or_404(db, workspace, agent_id)
    run = await _get_run_or_404(db, agent, run_id)
    if not run.get("tool_calls"):
        steps = await run_store.list_steps(db, str(run["id"]))
        run = {**run, "tool_calls": [
            {"tool": st.get("tool_name"), "ok": st.get("status") == "completed"}
            for st in steps if st.get("kind") in ("tool", "handoff") and st.get("tool_name")
        ]}
    try:
        return eval_service.create_case_from_run(
            db, str(workspace.id), run,
            suite_id=body.suite_id, expected_output=body.expected_output,
            input_text=body.input,
        )
    except Exception as exc:
        raise HTTPException(status_code=404, detail="Suite not found") from exc
