"""Agent team API (Phase 5 supervisor).

A Team is a supervisor agent plus member agents with roles. Endpoints:

- POST/GET /workspaces/{wid}/teams, GET/PATCH/DELETE .../teams/{team_id}
- POST .../teams/{team_id}/runs: run the team in sync, stream, or
  background mode, same contract as the single-agent runs API
  (POST .../agents/{id}/runs): sync blocks with the envelope, stream
  replays the stored steps as SSE, background returns 202 + run_id
  and posts the result to webhook_url when it finishes.
- GET .../teams/{team_id}/runs: list parent runs for the team
- GET .../teams/{team_id}/runs/{run_id}: parent trace with child runs
- GET .../teams/{team_id}/runs/{run_id}/stream: re-attach to a run's
  event stream
- POST .../teams/{team_id}/runs/{run_id}/continue: resume a paused
  run, or decide on a pending tool approval (same contract as the
  single-agent runs continue endpoint)

This is ``api/teams.py`` (agent teams). The workspace invites API is
``api/team.py`` (singular) and is untouched.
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
    agent_team_service,
    budget_service,
    outbound_webhooks,
    run_queue,
    run_store,
    supervisor_service,
)
from app.services.agent_team_service import TeamValidationError

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/workspaces/{workspace_id}/teams",
    tags=["Agent Teams"],
)


class TeamMemberIn(BaseModel):
    agent_id: str = Field(..., min_length=1, max_length=128)
    role: str = Field(..., min_length=1, max_length=128)
    description: str | None = Field(None, max_length=1000)


class TeamCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=256)
    description: str | None = Field(None, max_length=2000)
    supervisor_agent_id: str = Field(..., min_length=1, max_length=128)
    members: list[TeamMemberIn] = Field(..., min_length=1, max_length=10)
    routing_mode: str = Field("supervisor", max_length=32)
    max_handoffs: int | None = Field(None, ge=1, le=25)
    max_retries_per_member: int | None = Field(None, ge=0, le=3)


class TeamUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=256)
    description: str | None = Field(None, max_length=2000)
    supervisor_agent_id: str | None = Field(None, min_length=1, max_length=128)
    members: list[TeamMemberIn] | None = Field(None, min_length=1, max_length=10)
    routing_mode: str | None = Field(None, max_length=32)
    max_handoffs: int | None = Field(None, ge=1, le=25)
    max_retries_per_member: int | None = Field(None, ge=0, le=3)


class TeamRunCreate(BaseModel):
    input: str = Field(..., min_length=1, max_length=20000)
    session_id: str | None = Field(None, max_length=128)
    user_id: str | None = Field(None, max_length=128)
    # Same modes as the single-agent runs API: sync blocks with the
    # envelope, stream replays the stored steps as SSE, background
    # returns 202 + run_id and posts the result to webhook_url.
    mode: str = Field("sync", pattern="^(sync|stream|background)$")
    webhook_url: str | None = Field(None, max_length=2048)
    # How this run was started. An external caller passes "api" so its
    # runs show up as API runs in the trace list. Defaults to manual.
    trigger_source: str | None = Field(None, max_length=32)
    max_handoffs: int | None = Field(None, ge=1, le=25)
    max_turns: int | None = Field(None, ge=1, le=25)
    max_tokens_total: int | None = Field(None, ge=1)
    max_cost_usd: float | None = Field(None, ge=0)


async def _get_team_or_404(db: AnyDB, workspace: dict, team_id: UUID) -> dict:
    team = await agent_team_service.get_team_by_id(db, str(team_id))
    if team is None or str(team.get("workspace_id") or "") != str(workspace.id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Team not found")
    return team


def _budget_overrides(body: TeamRunCreate) -> dict:
    overrides: dict = {}
    if body.max_turns is not None:
        overrides["max_turns"] = body.max_turns
    if body.max_tokens_total is not None:
        overrides["max_tokens_total"] = body.max_tokens_total
    if body.max_cost_usd is not None:
        overrides["max_cost_usd"] = body.max_cost_usd
    return overrides


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_team(
    body: TeamCreate,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """Create a supervisor team. Members and supervisor are validated now."""
    try:
        team = await agent_team_service.create_team(
            db, str(workspace.id), body.name, body.supervisor_agent_id,
            [m.model_dump() for m in body.members],
            description=body.description,
            routing_mode=body.routing_mode,
            max_handoffs=body.max_handoffs,
            max_retries_per_member=body.max_retries_per_member,
            created_by=str(current_user.get("id") or ""),
        )
    except TeamValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return agent_team_service.public_team(team)


@router.get("")
async def list_teams(
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=100),
    db: AnyDB = Depends(get_db),
):
    """List teams in the workspace, newest first."""
    teams, total = await agent_team_service.list_workspace_teams(
        db, str(workspace.id), page=page, page_size=page_size,
    )
    return {
        "teams": [agent_team_service.public_team(t) for t in teams],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.get("/{team_id}")
async def get_team(
    team_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    db: AnyDB = Depends(get_db),
):
    team = await _get_team_or_404(db, workspace, team_id)
    return agent_team_service.public_team(team)


@router.patch("/{team_id}")
async def update_team(
    team_id: UUID,
    body: TeamUpdate,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    team = await _get_team_or_404(db, workspace, team_id)
    try:
        updated = await agent_team_service.update_team(
            db, team, body.model_dump(exclude_unset=True),
        )
    except TeamValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return agent_team_service.public_team(updated)


@router.delete("/{team_id}")
async def delete_team(
    team_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    team = await _get_team_or_404(db, workspace, team_id)
    await agent_team_service.delete_team(db, team)
    return {"deleted": True, "team_id": str(team["id"])}


async def _run_team_background(
    db: AnyDB, team: dict, run: dict, body: TeamRunCreate, user_id: str | None
) -> None:
    """Background-mode worker: run the team, then notify the webhook."""
    try:
        result = await supervisor_service.run_team(
            db, team, body.input,
            session_id=run.get("session_id"),
            user_id=user_id,
            budget_overrides=_budget_overrides(body),
            max_handoffs=body.max_handoffs,
            existing_run=run,
            trigger_source=body.trigger_source,
        )
    except Exception as exc:  # noqa: BLE001 - background failures are recorded, not raised
        logger.exception("background team run %s failed: %s", run.get("id"), exc)
        # run_team finishes the row itself once the loop starts, but a
        # failure before that (e.g. the supervisor was deleted) would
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
    await _notify_team_run_finished(db, team, result)


async def _notify_team_run_finished(db: AnyDB, team: dict, result: dict) -> None:
    """Fan a finished team run out to webhook subscriptions and re-check budget.

    Best-effort: a dead subscriber never fails the run.
    """
    workspace_id = team.get("workspace_id")
    if not workspace_id:
        return
    status = result.get("status")
    event = outbound_webhooks.run_event_for_status(status)
    try:
        await outbound_webhooks.notify_run_finished(
            db, str(workspace_id), event, dict(result, team_id=str(team.get("id") or "")),
        )
    except Exception as exc:  # noqa: BLE001 - a dead subscriber never fails the run
        logger.warning("team run event dispatch failed: %s", exc)
    try:
        await budget_service.check_budget_and_notify(db, str(workspace_id))
    except Exception:  # noqa: BLE001 - the budget check never fails the run
        pass


async def _team_run_events(db: AnyDB, run: dict, redact_content: bool = False):
    """Replay a team run's stored steps as SSE events, then wait for it.

    Same shape as the agent stream: model steps become ModelDelta,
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
                "team_id": fresh.get("team_id"), "status": fresh.get("status"),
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


@router.post("/{team_id}/runs", status_code=status.HTTP_200_OK)
async def run_team_endpoint(
    team_id: UUID,
    body: TeamRunCreate,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """Run the team: the supervisor delegates to members, then synthesizes.

    Sync blocks until the supervisor finishes or fails. Stream replays
    the stored steps as SSE while the run goes. Background returns 202
    + run_id at once and posts the result to webhook_url when done.
    Each delegation is a first-class sub-run; the response links every
    child run id with its own tokens and cost.
    """
    team = await _get_team_or_404(db, workspace, team_id)
    user_id = body.user_id or str(current_user.get("id") or "")
    if body.mode == "background":
        from app.services.execution_engine import schedule as _schedule

        supervisor = await _get_supervisor_agent(db, team)
        run = await run_store.create_run(
            db, supervisor, body.input,
            session_id=body.session_id, user_id=user_id,
            team_id=str(team["id"]), trigger_source=body.trigger_source,
        )
        _schedule(db, lambda: _run_team_background(db, team, run, body, user_id), job=run_queue.descriptor("team_run", run["id"], team.get("workspace_id"), run_queue.run_payload(body, user_id)))
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content={
                "run_id": str(run["id"]),
                "team_run_id": str(run["id"]),
                "session_id": run.get("session_id"),
                "status": "pending",
            },
        )
    if body.mode == "stream":
        from app.services.execution_engine import schedule as _schedule

        supervisor = await _get_supervisor_agent(db, team)
        run = await run_store.create_run(
            db, supervisor, body.input,
            session_id=body.session_id, user_id=user_id,
            team_id=str(team["id"]), trigger_source=body.trigger_source,
        )
        _schedule(db, lambda: _run_team_background(db, team, run, body, user_id), job=run_queue.descriptor("team_run", run["id"], team.get("workspace_id"), run_queue.run_payload(body, user_id)))
        return StreamingResponse(_team_run_events(db, run), media_type="text/event-stream")
    try:
        result = await supervisor_service.run_team(
            db, team, body.input,
            session_id=body.session_id,
            user_id=user_id,
            budget_overrides=_budget_overrides(body),
            max_handoffs=body.max_handoffs,
            trigger_source=body.trigger_source,
        )
    except supervisor_service.TeamRunError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except Exception as exc:  # noqa: BLE001 - cause in the response, not only logs (#434)
        logger.exception("team run endpoint failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Team run failed: {exc}"[:500],
        ) from exc
    await _notify_team_run_finished(db, team, result)
    return result


async def _get_supervisor_agent(db: AnyDB, team: dict) -> dict:
    """Load the team's supervisor agent (or 400 when it is gone)."""
    supervisor = await agent_service.get_agent_by_id(db, str(team["supervisor_agent_id"]))
    if supervisor is None or supervisor.get("deleted_at"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="supervisor agent not found or deleted")
    return supervisor


@router.get("/{team_id}/runs")
async def list_team_runs(
    team_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    current_user: UserRow = Depends(get_current_user_or_guest),
    status_filter: str | None = Query(None, alias="status"),
    trigger_source: str | None = Query(None, description="manual, api, schedule, webhook"),
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=100),
    db: AnyDB = Depends(get_db),
):
    """List parent runs for the team, newest first."""
    team = await _get_team_or_404(db, workspace, team_id)
    runs, total = await run_store.list_runs(
        db, workspace_id=str(workspace.id), team_id=str(team["id"]),
        status=status_filter, page=page, page_size=page_size,
        parent_only=True, trigger_source=trigger_source,
    )
    return {
        "runs": [run_store.public_run(r, redact_content=is_guest_user(current_user)) for r in runs],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.get("/{team_id}/runs/{run_id}/stream")
async def stream_team_run(
    team_id: UUID,
    run_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    current_user: UserRow = Depends(get_current_user_or_guest),
    db: AnyDB = Depends(get_db),
):
    """Re-attach to a team run's event stream (same events as POST stream)."""
    team = await _get_team_or_404(db, workspace, team_id)
    run = await run_store.get_run(db, str(run_id))
    if (
        run is None
        or str(run.get("team_id") or "") != str(team["id"])
        or run.get("parent_run_id")
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Team run not found")
    return StreamingResponse(
        _team_run_events(db, run, redact_content=is_guest_user(current_user)),
        media_type="text/event-stream",
    )


@router.get("/{team_id}/runs/{run_id}")
async def get_team_run(
    team_id: UUID,
    run_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    current_user: UserRow = Depends(get_current_user_or_guest),
    db: AnyDB = Depends(get_db),
):
    """Parent trace for a team run, with each child run expanded."""
    team = await _get_team_or_404(db, workspace, team_id)
    run = await run_store.get_run(db, str(run_id))
    if (
        run is None
        or str(run.get("team_id") or "") != str(team["id"])
        or run.get("parent_run_id")
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Team run not found")
    return await supervisor_service.team_run_trace(db, run, redact_content=is_guest_user(current_user))


@router.post("/{team_id}/runs/{run_id}/continue")
async def continue_team_run(
    team_id: UUID,
    run_id: UUID,
    body: ContinueRun | None = None,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """Resume a paused team run, or decide on a pending tool approval.

    Same contract as the single-agent runs continue endpoint: the
    parent run row is the supervisor's loop, so the decision resumes
    it from its checkpoint. Only a registry tool call ever parks at
    an approval gate (delegate tools never pause), so the pending
    call always resolves here. Awaiting-approval with no decision is
    a 400: a bare continue must never silently approve a write.
    """
    from app.core.db import now_iso

    team = await _get_team_or_404(db, workspace, team_id)
    run = await run_store.get_run(db, str(run_id))
    if (
        run is None
        or str(run.get("team_id") or "") != str(team["id"])
        or run.get("parent_run_id")
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Team run not found")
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
    supervisor = await _get_supervisor_agent(db, team)
    result = await agent_runtime.continue_run(
        db, run, supervisor, user_id=str(current_user.get("id") or ""),
        decision=decision,
    )
    return _envelope(result)


@router.post("/{team_id}/runs/{run_id}/cancel")
async def cancel_team_run(
    team_id: UUID,
    run_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    """Cancel a team run. Same contract as the single-agent cancel: a
    pending or parked run ends at once as cancelled, a running run is
    flagged and stops before its next turn. In-flight member runs are
    cancelled too, so the team stops spending instead of finishing
    delegations after the parent is gone. A run cancelled at once
    comes back with status cancelled, and its webhook goes out as
    run.cancelled."""
    team = await _get_team_or_404(db, workspace, team_id)
    run = await run_store.get_run(db, str(run_id))
    if (
        run is None
        or str(run.get("team_id") or "") != str(team["id"])
        or run.get("parent_run_id")
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Team run not found")
    supervisor = await _get_supervisor_agent(db, team)
    try:
        outcome = await agent_runtime.request_run_cancel(db, run, supervisor)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    await agent_runtime.cancel_child_runs(db, str(run["id"]))
    if outcome == "cancelled":
        await _notify_team_run_finished(
            db, team, dict(run_store.public_run(run), team_id=str(team["id"])),
        )
    return run_store.public_run(run)


# ─── Inbound webhook token ──────────────────────────


@router.post("/{team_id}/webhook-token")
async def get_team_webhook_token(
    team_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.ADMIN)),
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """Get (or lazily generate) the inbound webhook token for a team (Admin+).

    POSTing to ``/api/v1/webhooks/{token}`` starts a team run with
    ``trigger_source="webhook"``. The token is a secret - treat it
    like a password.
    """
    from app.services import inbound_webhooks

    team = await _get_team_or_404(db, workspace, team_id)
    row = inbound_webhooks.issue_token(
        db, str(workspace.id), "team", str(team["id"]),
        created_by=str(current_user.get("id") or ""),
    )
    return inbound_webhooks.token_response(row)


@router.post("/{team_id}/webhook-token/rotate")
async def rotate_team_webhook_token(
    team_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.ADMIN)),
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """Issue a new inbound webhook token for a team (Admin+).

    The old token stops working at once: it answers 404 on the
    inbound webhook URL.
    """
    from app.services import inbound_webhooks

    team = await _get_team_or_404(db, workspace, team_id)
    row = inbound_webhooks.rotate_token(
        db, str(workspace.id), "team", str(team["id"]),
        created_by=str(current_user.get("id") or ""),
    )
    return inbound_webhooks.token_response(row)
