"""Orchestrator API.

An Orchestrator is a strategy (supervisor, sequential, or parallel)
plus member agents with roles and an explicit order. Endpoints:

- POST/GET /workspaces/{wid}/orchestrators, GET/PATCH/DELETE .../orchestrators/{orchestrator_id}
- POST .../orchestrators/{orchestrator_id}/runs: run the orchestrator
  in sync, stream, or background mode, same contract as the team runs
  API: sync blocks with the envelope, stream replays the stored steps
  as SSE, background returns 202 + run_id and posts the result to
  webhook_url when it finishes.
- GET .../orchestrators/{orchestrator_id}/runs: list parent runs
- GET .../orchestrators/{orchestrator_id}/runs/{run_id}: parent trace
  with child runs
- GET .../orchestrators/{orchestrator_id}/runs/{run_id}/stream:
  re-attach to a run's event stream
- POST .../orchestrators/{orchestrator_id}/runs/{run_id}/continue:
  resume a paused run, or decide on a pending tool approval. Returns
  202 at once and finishes the resume in the background: the resume
  runs the rest of the member chain, past Heroku's 30s router
  timeout, so a synchronous reply would come back 503 while the run
  actually completed. Watch the outcome on the run stream or GET run.
"""

import asyncio
import json
import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.api.agent_runs import ContinueRun, _envelope, _post_webhook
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
    orchestrator_runner,
    orchestrator_service,
    outbound_webhooks,
    run_queue,
    run_store,
    supervisor_service,
)
from app.services.orchestrator_service import OrchestratorValidationError

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/workspaces/{workspace_id}/orchestrators",
    tags=["Orchestrators"],
)


class OrchestratorMemberIn(BaseModel):
    agent_id: str = Field(..., min_length=1, max_length=128)
    role: str = Field(..., min_length=1, max_length=128)
    description: str | None = Field(None, max_length=1000)


class OrchestratorCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=256)
    description: str | None = Field(None, max_length=2000)
    supervisor_agent_id: str | None = Field(None, min_length=1, max_length=128)
    members: list[OrchestratorMemberIn] = Field(..., min_length=1, max_length=10)
    strategy: str = Field("supervisor", max_length=32)
    max_handoffs: int | None = Field(None, ge=1, le=25)
    max_retries_per_member: int | None = Field(None, ge=0, le=3)


class OrchestratorUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=256)
    description: str | None = Field(None, max_length=2000)
    supervisor_agent_id: str | None = Field(None, min_length=1, max_length=128)
    members: list[OrchestratorMemberIn] | None = Field(None, min_length=1, max_length=10)
    strategy: str | None = Field(None, max_length=32)
    max_handoffs: int | None = Field(None, ge=1, le=25)
    max_retries_per_member: int | None = Field(None, ge=0, le=3)


class OrchestratorRunCreate(BaseModel):
    input: str = Field(..., min_length=1, max_length=20000)
    session_id: str | None = Field(None, max_length=128)
    user_id: str | None = Field(None, max_length=128)
    # Same modes as the team runs API: sync blocks with the envelope,
    # stream replays the stored steps as SSE, background returns 202 +
    # run_id and posts the result to webhook_url.
    mode: str = Field("sync", pattern="^(sync|stream|background)$")
    webhook_url: str | None = Field(None, max_length=2048)
    # How this run was started. An external caller passes "api" so its
    # runs show up as API runs in the trace list. Defaults to manual.
    trigger_source: str | None = Field(None, max_length=32)
    max_handoffs: int | None = Field(None, ge=1, le=25)
    max_turns: int | None = Field(None, ge=1, le=25)
    max_tokens_total: int | None = Field(None, ge=1)
    max_cost_usd: float | None = Field(None, ge=0)


async def _get_orchestrator_or_404(db: AnyDB, workspace: dict, orchestrator_id: UUID) -> dict:
    orchestrator = await orchestrator_service.get_orchestrator_by_id(db, str(orchestrator_id))
    if orchestrator is None or str(orchestrator.get("workspace_id") or "") != str(workspace.id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Orchestrator not found")
    return orchestrator


def _budget_overrides(body: OrchestratorRunCreate) -> dict:
    overrides: dict = {}
    if body.max_turns is not None:
        overrides["max_turns"] = body.max_turns
    if body.max_tokens_total is not None:
        overrides["max_tokens_total"] = body.max_tokens_total
    if body.max_cost_usd is not None:
        overrides["max_cost_usd"] = body.max_cost_usd
    return overrides


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_orchestrator(
    body: OrchestratorCreate,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """Create an orchestrator. Members, supervisor and strategy are validated now."""
    try:
        orchestrator = await orchestrator_service.create_orchestrator(
            db, str(workspace.id), body.name,
            [m.model_dump() for m in body.members],
            supervisor_agent_id=body.supervisor_agent_id,
            description=body.description,
            strategy=body.strategy,
            max_handoffs=body.max_handoffs,
            max_retries_per_member=body.max_retries_per_member,
            created_by=str(current_user.get("id") or ""),
        )
    except OrchestratorValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return orchestrator_service.public_orchestrator(orchestrator)


@router.get("")
async def list_orchestrators(
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=100),
    db: AnyDB = Depends(get_db),
):
    """List orchestrators in the workspace, newest first."""
    orchestrators, total = await orchestrator_service.list_workspace_orchestrators(
        db, str(workspace.id), page=page, page_size=page_size,
    )
    return {
        "orchestrators": [orchestrator_service.public_orchestrator(o) for o in orchestrators],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.get("/{orchestrator_id}")
async def get_orchestrator(
    orchestrator_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    db: AnyDB = Depends(get_db),
):
    orchestrator = await _get_orchestrator_or_404(db, workspace, orchestrator_id)
    return orchestrator_service.public_orchestrator(orchestrator)


@router.patch("/{orchestrator_id}")
async def update_orchestrator(
    orchestrator_id: UUID,
    body: OrchestratorUpdate,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    orchestrator = await _get_orchestrator_or_404(db, workspace, orchestrator_id)
    try:
        updated = await orchestrator_service.update_orchestrator(
            db, orchestrator, body.model_dump(exclude_unset=True),
        )
    except OrchestratorValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return orchestrator_service.public_orchestrator(updated)


@router.delete("/{orchestrator_id}")
async def delete_orchestrator(
    orchestrator_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    orchestrator = await _get_orchestrator_or_404(db, workspace, orchestrator_id)
    await orchestrator_service.delete_orchestrator(db, orchestrator)
    return {"deleted": True, "orchestrator_id": str(orchestrator["id"])}


async def _run_orchestrator_background(
    db: AnyDB, orchestrator: dict, run: dict, body: OrchestratorRunCreate, user_id: str | None
) -> None:
    """Background-mode worker: run the orchestrator, then notify the webhook."""
    try:
        result = await orchestrator_runner.run_orchestrator(
            db, orchestrator, body.input,
            session_id=run.get("session_id"),
            user_id=user_id,
            budget_overrides=_budget_overrides(body),
            max_handoffs=body.max_handoffs,
            existing_run=run,
            trigger_source=body.trigger_source,
        )
    except Exception as exc:  # noqa: BLE001 - background failures are recorded, not raised
        logger.exception("background orchestrator run %s failed: %s", run.get("id"), exc)
        # run_orchestrator finishes the row itself once the run starts,
        # but a failure before that (e.g. a member was deleted) would
        # leave it "running" forever. Finish it here so the trace
        # always ends in a terminal state.
        try:
            fresh = await run_store.get_run(db, str(run["id"]))
            if fresh is not None and fresh.get("status") not in ("completed", "failed", "cancelled"):
                run_store.finish_run(db, fresh, "failed", error_message=str(exc))
        except Exception:
            pass
        result = {"run_id": str(run["id"]), "status": "failed", "error": str(exc)}
    if body.webhook_url:
        await _post_webhook(body.webhook_url, result)
    await _notify_orchestrator_run_finished(db, orchestrator, result)


async def _notify_orchestrator_run_finished(db: AnyDB, orchestrator: dict, result: dict) -> None:
    """Fan a finished orchestrator run out to webhook subscriptions and re-check budget.

    Best-effort: a dead subscriber never fails the run. The per-call
    ``webhook_url`` post above stays as well; the subscription fan-out
    is in addition, not instead.
    """
    workspace_id = orchestrator.get("workspace_id")
    if not workspace_id:
        return
    status = result.get("status")
    event = outbound_webhooks.run_event_for_status(status)
    try:
        await outbound_webhooks.notify_run_finished(
            db, str(workspace_id), event,
            dict(result, orchestrator_id=str(orchestrator.get("id") or "")),
        )
    except Exception as exc:  # noqa: BLE001 - a dead subscriber never fails the run
        logger.warning("orchestrator run event dispatch failed: %s", exc)
    try:
        await budget_service.check_budget_and_notify(db, str(workspace_id))
    except Exception:  # noqa: BLE001 - the budget check never fails the run
        pass


async def _orchestrator_run_events(db: AnyDB, run: dict, redact_content: bool = False):
    """Replay an orchestrator run's stored steps as SSE events, then wait for it.

    Same shape as the team stream: model steps become ModelDelta,
    handoff steps become ToolCallCompleted, and the run ends with
    RunCompleted / RunFailed / RunPaused. A finished run replays and
    ends at once; a live run waits up to 60 seconds for new steps.
    """
    seen = 0
    deadline = asyncio.get_event_loop().time() + 60
    while True:
        fresh = await run_store.get_run(db, str(run["id"]))
        steps = await run_store.list_steps(db, str(run["id"]))
        if not seen:
            yield "event: RunStarted\ndata: " + json.dumps({
                "type": "run_started", "run_id": str(run["id"]),
                "session_id": None if redact_content else fresh.get("session_id"),
                "orchestrator_id": fresh.get("orchestrator_id"), "status": fresh.get("status"),
            }, default=str) + "\n\n"
        for step in steps[seen:]:
            kind = step.get("kind")
            if kind == "model":
                name, payload = "ModelDelta", {
                    "type": "model_delta", "run_id": str(run["id"]),
                    "content": "" if redact_content else (step.get("output") or ""),
                    "model": step.get("model"),
                    "usage": {
                        "prompt_tokens": step.get("prompt_tokens") or 0,
                        "completion_tokens": step.get("completion_tokens") or 0,
                        "cost_usd": step.get("cost_usd") or 0.0,
                    },
                }
            elif kind == "handoff":
                name, payload = "ToolCallCompleted", {
                    "type": "tool_call_completed", "run_id": str(run["id"]),
                    "tool": step.get("tool_name"),
                    "ok": step.get("status") == "completed",
                    "attempts": step.get("attempts") or 1,
                    "output": None if redact_content else step.get("output"),
                }
            else:
                continue
            yield f"event: {name}\ndata: {json.dumps(payload, default=str)}\n\n"
        seen = len(steps)
        status = (fresh or {}).get("status")
        if status in ("completed", "failed", "cancelled", "paused", "awaiting_approval"):
            if status in ("paused", "awaiting_approval"):
                name, event_type = "RunPaused", "run_paused"
            else:
                name = "RunCompleted" if status == "completed" else "RunFailed"
                event_type = "run_completed" if status == "completed" else "run_failed"
            yield "event: " + name + "\ndata: " + json.dumps({
                "type": event_type,
                "run_id": str(run["id"]),
                "session_id": None if redact_content else fresh.get("session_id"),
                "status": status,
                "output": None if redact_content else fresh.get("output"),
                "error": None if redact_content else fresh.get("error_message"),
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


@router.post("/{orchestrator_id}/runs", status_code=status.HTTP_200_OK)
async def run_orchestrator_endpoint(
    orchestrator_id: UUID,
    body: OrchestratorRunCreate,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """Run the orchestrator: members run per the strategy, then the result.

    Sync blocks until the run finishes or fails. Stream replays the
    stored steps as SSE while the run goes. Background returns 202 +
    run_id at once and posts the result to webhook_url when done.
    Each member run is a first-class sub-run; the response links every
    child run id with its own tokens and cost.
    """
    orchestrator = await _get_orchestrator_or_404(db, workspace, orchestrator_id)
    user_id = body.user_id or str(current_user.get("id") or "")
    if body.mode == "background":
        from app.services.execution_engine import schedule as _schedule

        run_agent = await _get_run_agent(db, orchestrator)
        run = await run_store.create_run(
            db, run_agent, body.input,
            session_id=body.session_id, user_id=user_id,
            orchestrator_id=str(orchestrator["id"]), trigger_source=body.trigger_source,
        )
        _schedule(db, lambda: _run_orchestrator_background(db, orchestrator, run, body, user_id), job=run_queue.descriptor("orchestrator_run", run["id"], orchestrator.get("workspace_id"), run_queue.run_payload(body, user_id)))
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content={
                "run_id": str(run["id"]),
                "orchestrator_run_id": str(run["id"]),
                "session_id": run.get("session_id"),
                "status": "pending",
            },
        )
    if body.mode == "stream":
        from app.services.execution_engine import schedule as _schedule

        run_agent = await _get_run_agent(db, orchestrator)
        run = await run_store.create_run(
            db, run_agent, body.input,
            session_id=body.session_id, user_id=user_id,
            orchestrator_id=str(orchestrator["id"]), trigger_source=body.trigger_source,
        )
        _schedule(db, lambda: _run_orchestrator_background(db, orchestrator, run, body, user_id), job=run_queue.descriptor("orchestrator_run", run["id"], orchestrator.get("workspace_id"), run_queue.run_payload(body, user_id)))
        return StreamingResponse(_orchestrator_run_events(db, run), media_type="text/event-stream")
    try:
        result = await orchestrator_runner.run_orchestrator(
            db, orchestrator, body.input,
            session_id=body.session_id,
            user_id=user_id,
            budget_overrides=_budget_overrides(body),
            max_handoffs=body.max_handoffs,
            trigger_source=body.trigger_source,
        )
    except orchestrator_runner.OrchestratorRunError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except Exception as exc:  # noqa: BLE001 - cause in the response, not only logs (#434)
        logger.exception("orchestrator run endpoint failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Orchestrator run failed: {exc}"[:500],
        ) from exc
    await _notify_orchestrator_run_finished(db, orchestrator, result)
    return result


async def _get_run_agent(db: AnyDB, orchestrator: dict) -> dict:
    """Load the agent the parent run row belongs to: supervisor, else first member."""
    supervisor_id = orchestrator.get("supervisor_agent_id")
    if supervisor_id:
        agent = await agent_service.get_agent_by_id(db, str(supervisor_id))
        if agent is not None and not agent.get("deleted_at"):
            return agent
    members = orchestrator.get("members") or []
    if members:
        agent = await agent_service.get_agent_by_id(db, str(members[0].get("agent_id")))
        if agent is not None and not agent.get("deleted_at"):
            return agent
    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="orchestrator has no usable agent for the run")


@router.get("/{orchestrator_id}/runs")
async def list_orchestrator_runs(
    orchestrator_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    current_user: UserRow = Depends(get_current_user_or_guest),
    status_filter: str | None = Query(None, alias="status"),
    trigger_source: str | None = Query(None, description="manual, api, schedule, webhook"),
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=100),
    db: AnyDB = Depends(get_db),
):
    """List parent runs for the orchestrator, newest first."""
    orchestrator = await _get_orchestrator_or_404(db, workspace, orchestrator_id)
    runs, total = await run_store.list_runs(
        db, workspace_id=str(workspace.id), orchestrator_id=str(orchestrator["id"]),
        status=status_filter, page=page, page_size=page_size,
        parent_only=True, trigger_source=trigger_source,
    )
    return {
        "runs": [run_store.public_run(r, redact_content=is_guest_user(current_user)) for r in runs],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.get("/{orchestrator_id}/runs/{run_id}/stream")
async def stream_orchestrator_run(
    orchestrator_id: UUID,
    run_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    current_user: UserRow = Depends(get_current_user_or_guest),
    db: AnyDB = Depends(get_db),
):
    """Re-attach to an orchestrator run's event stream (same events as POST stream)."""
    orchestrator = await _get_orchestrator_or_404(db, workspace, orchestrator_id)
    run = await run_store.get_run(db, str(run_id))
    if (
        run is None
        or str(run.get("orchestrator_id") or "") != str(orchestrator["id"])
        or run.get("parent_run_id")
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Orchestrator run not found")
    return StreamingResponse(
        _orchestrator_run_events(db, run, redact_content=is_guest_user(current_user)),
        media_type="text/event-stream",
    )


@router.get("/{orchestrator_id}/runs/{run_id}")
async def get_orchestrator_run(
    orchestrator_id: UUID,
    run_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    current_user: UserRow = Depends(get_current_user_or_guest),
    db: AnyDB = Depends(get_db),
):
    """Parent trace for an orchestrator run, with each child run expanded."""
    orchestrator = await _get_orchestrator_or_404(db, workspace, orchestrator_id)
    run = await run_store.get_run(db, str(run_id))
    if (
        run is None
        or str(run.get("orchestrator_id") or "") != str(orchestrator["id"])
        or run.get("parent_run_id")
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Orchestrator run not found")
    return await supervisor_service.orchestrator_run_trace(db, run, redact_content=is_guest_user(current_user))


async def _continue_orchestrator_background(
    db: AnyDB, orchestrator: dict, run: dict, run_agent: dict, user_id: str, decision: dict | None,
) -> None:
    """Background-mode worker: resume a paused run, then notify.

    The continue endpoint returns 202 at once (Heroku's router kills
    any response past 30s, and a resume runs the rest of the member
    chain), so the resume finishes here. The run stream / GET run is
    how the caller watches the outcome. A terminal result notifies
    webhook subscribers, same as a finished background run.
    """
    result: dict | None = None
    try:
        # Re-read the row: the run may have been cancelled between the
        # 202 and this task starting, and the resume gates on status.
        fresh = await run_store.get_run(db, str(run["id"])) or run
        if (fresh.get("checkpoint") or {}).get("messages"):
            # Supervisor strategy: the parent row is the supervisor loop,
            # so its checkpoint resumes here.
            result = _envelope(await agent_runtime.continue_run(
                db, fresh, run_agent, user_id=user_id, decision=decision,
            ))
        elif fresh.get("status") in ("paused", "awaiting_approval"):
            # Sequential / parallel: the checkpoint lives on the parked
            # child run. Continue that child, then resume the member
            # chain after it.
            try:
                resumed = await orchestrator_runner.resume_orchestrator(
                    db, orchestrator, fresh, user_id=user_id,
                    decision=decision, trigger_source=fresh.get("trigger_source"),
                )
            except orchestrator_runner.OrchestratorRunError as exc:
                result = {
                    "run_id": str(run["id"]),
                    "status": "failed",
                    "error": str(exc),
                }
            else:
                if resumed is None:
                    # Nothing parked to resume: report, don't re-run.
                    result = _envelope(await agent_runtime.continue_run(
                        db, fresh, run_agent, user_id=user_id, decision=decision,
                    ))
                else:
                    result = {
                        **resumed,
                        "session_id": run.get("session_id"),
                        "usage": resumed.get("total_usage") or {},
                        "tool_calls": [],
                        "pending_approval": None,
                    }
        else:
            result = _envelope(await agent_runtime.continue_run(
                db, fresh, run_agent, user_id=user_id, decision=decision,
            ))
    except Exception as exc:  # noqa: BLE001 - background failures are recorded, not raised
        logger.exception("background orchestrator continue %s failed: %s", run.get("id"), exc)
        result = {"run_id": str(run["id"]), "status": "failed", "error": str(exc)}
    # The no-checkpoint path returns a failed envelope without
    # finishing the row: finish it here so polling the run sees the
    # outcome instead of a run stuck non-terminal forever. The resume
    # paths finish the row themselves, so this is a no-op for them.
    # A failed run keeps no pending approval: nobody can approve a
    # run that already ended.
    try:
        fresh = await run_store.get_run(db, str(run["id"]))
        if (
            fresh is not None
            and result is not None
            and result.get("status") in ("completed", "failed", "cancelled")
            and fresh.get("status") not in ("completed", "failed", "cancelled")
        ):
            fresh["pending_approval"] = None
            run_store.finish_run(
                db, fresh, str(result["status"]),
                output=result.get("output"),
                error_message=result.get("error"),
            )
    except Exception:
        pass
    if result is not None and result.get("status") in ("completed", "failed", "cancelled"):
        await _notify_orchestrator_run_finished(db, orchestrator, result)


@router.post("/{orchestrator_id}/runs/{run_id}/continue", status_code=status.HTTP_202_ACCEPTED)
async def continue_orchestrator_run(
    orchestrator_id: UUID,
    run_id: UUID,
    body: ContinueRun | None = None,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """Resume a paused orchestrator run, or decide on a pending tool approval.

    Returns 202 at once and finishes the resume in the background:
    the resume runs the rest of the member chain, which outlasts
    Heroku's 30s router timeout, so a synchronous reply would come
    back 503 while the run actually completed. Watch the outcome on
    the run stream (GET .../runs/{run_id}/stream) or GET .../runs/{run_id}.

    Same resume semantics as before: a supervisor parent resumes from
    its own checkpoint, a sequential/parallel parent continues the
    parked child and the member chain after it, and a second approval
    gate re-parks the run. Only the timing changed: the final envelope
    lives on the run row, not in this response. Awaiting-approval with
    no decision is still a 400: a bare continue must never silently
    approve a write.
    """
    from app.core.db import now_iso
    from app.services.execution_engine import schedule as _schedule

    orchestrator = await _get_orchestrator_or_404(db, workspace, orchestrator_id)
    run = await run_store.get_run(db, str(run_id))
    if (
        run is None
        or str(run.get("orchestrator_id") or "") != str(orchestrator["id"])
        or run.get("parent_run_id")
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Orchestrator run not found")
    if run.get("status") == "awaiting_approval" and (body is None or body.decision is None):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Run is waiting for an approval decision: send {decision: approve|reject|edit}.",
        )
    decision = None
    if body is not None and body.decision is not None:
        # Four-eyes: the member who started the run cannot approve
        # its own parked write when another approver exists. Same
        # check and audit as the single-agent continue endpoint.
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
    run_agent = await _get_run_agent(db, orchestrator)
    user_id = str(current_user.get("id") or "")
    _schedule(
        db,
        lambda: _continue_orchestrator_background(
            db, orchestrator, run, run_agent, user_id, decision,
        ),
        job=run_queue.descriptor(
            "orchestrator_continue", run["id"], orchestrator.get("workspace_id"),
            {"user_id": user_id, "decision": decision, "continue": True},
        ),
    )
    return {
        "run_id": str(run["id"]),
        "orchestrator_run_id": str(run["id"]),
        "session_id": run.get("session_id"),
        "status": "running",
    }


@router.post("/{orchestrator_id}/runs/{run_id}/cancel")
async def cancel_orchestrator_run(
    orchestrator_id: UUID,
    run_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    """Cancel an orchestrator run. Same contract as the single-agent
    cancel: a pending or parked run ends at once as cancelled, a
    running run is flagged and stops before its next member or turn.
    In-flight member runs are cancelled too, so the orchestrator stops
    spending instead of finishing members after the parent is gone. A
    run cancelled at once comes back with status cancelled, and its
    webhook goes out as run.cancelled."""
    orchestrator = await _get_orchestrator_or_404(db, workspace, orchestrator_id)
    run = await run_store.get_run(db, str(run_id))
    if (
        run is None
        or str(run.get("orchestrator_id") or "") != str(orchestrator["id"])
        or run.get("parent_run_id")
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Orchestrator run not found")
    run_agent = await _get_run_agent(db, orchestrator)
    try:
        outcome = await agent_runtime.request_run_cancel(db, run, run_agent)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    await agent_runtime.cancel_child_runs(db, str(run["id"]))
    if outcome == "cancelled":
        await _notify_orchestrator_run_finished(
            db, orchestrator,
            dict(run_store.public_run(run), orchestrator_id=str(orchestrator["id"])),
        )
    return run_store.public_run(run)


# ─── Inbound webhook token ──────────────────────────


@router.post("/{orchestrator_id}/webhook-token")
async def get_orchestrator_webhook_token(
    orchestrator_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.ADMIN)),
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """Get (or lazily generate) the inbound webhook token for an orchestrator (Admin+).

    POSTing to ``/api/v1/webhooks/{token}`` starts an orchestrator run
    with ``trigger_source="webhook"``. The token is a secret - treat it
    like a password.
    """
    from app.services import inbound_webhooks

    orchestrator = await _get_orchestrator_or_404(db, workspace, orchestrator_id)
    row = inbound_webhooks.issue_token(
        db, str(workspace.id), "orchestrator", str(orchestrator["id"]),
        created_by=str(current_user.get("id") or ""),
    )
    return inbound_webhooks.token_response(row)


@router.post("/{orchestrator_id}/webhook-token/rotate")
async def rotate_orchestrator_webhook_token(
    orchestrator_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.ADMIN)),
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """Issue a new inbound webhook token for an orchestrator (Admin+).

    The old token stops working at once: it answers 404 on the
    inbound webhook URL.
    """
    from app.services import inbound_webhooks

    orchestrator = await _get_orchestrator_or_404(db, workspace, orchestrator_id)
    row = inbound_webhooks.rotate_token(
        db, str(workspace.id), "orchestrator", str(orchestrator["id"]),
        created_by=str(current_user.get("id") or ""),
    )
    return inbound_webhooks.token_response(row)

