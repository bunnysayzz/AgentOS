"""Inbound webhook triggers for workflows and runs.

External systems fire a trigger by POSTing to
``/api/v1/webhooks/{token}`` - the token is generated per target and IS
the secret (no user session required, which is what lets GitHub, Stripe,
cron services etc. call it).

One token, one target: the token row records the target type
(workflow, agent, team, orchestrator) and id. A workflow token fires
an execution and the request body becomes the execution's input_data.
A run token (agent, team, orchestrator) starts the matching run
through the runs API with ``trigger_source="webhook"`` and the body
as its input.

Production workflow path fires a live execution, and only for a
published (ACTIVE) workflow - a draft's webhook answers 404 on the
production path. The same URL with ``?test=1`` fires a test execution
(``is_test: true``, deliveries stubbed per plan section 7.3) and works
for drafts too, so a workflow can be exercised before publishing.

Every delivery is recorded in ``webhook_logs`` (inbound, with the
target id and the outcome). A replayed delivery - same token plus
payload hash inside 300 seconds - is answered from the first delivery
record instead of running the target again.
"""

import json
import logging
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status

from app.core.database import get_db
from app.core.db import AnyDB
from app.services import inbound_webhooks, run_queue, webhook_debugger, workflow_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/webhooks", tags=["Webhooks"])

# The token never lands in a log row: the logged URL is the bare path.
_LOG_URL = "/api/v1/webhooks"


def _input_text(payload: Any) -> str:
    """The run input a delivery payload carries.

    A string payload is the input as-is; a dict with a string
    ``input`` uses that; anything else is JSON. Capped at the runs
    API input length.
    """
    if isinstance(payload, str):
        text = payload
    elif isinstance(payload, dict) and isinstance(payload.get("input"), str):
        text = payload["input"]
    else:
        text = json.dumps(payload, default=str)
    return (text[:20000] or "{}")


def _log_delivery(
    db: AnyDB,
    workspace_id: str,
    target_id: str,
    dedupe: str,
    payload: Any,
    status_code: int,
    response: dict | None = None,
    error: str | None = None,
) -> dict:
    """Record an inbound delivery in webhook_logs, like the debugger logs."""
    return webhook_debugger.log_webhook(
        db,
        workspace_id,
        target_id,
        direction="inbound",
        method="POST",
        url=_LOG_URL,
        body=json.dumps(payload, default=str)[:4000] if payload is not None else None,
        status_code=status_code,
        response_body=json.dumps(response, default=str) if response is not None else None,
        error=error,
        dedupe_key=dedupe,
    )


async def _start_agent_run(db: AnyDB, agent: dict, payload: Any) -> dict:
    """Start an agent run in the background, the way the runs API does."""
    from app.api.agent_runs import RunCreate, _run_background
    from app.services import run_store
    from app.services.execution_engine import schedule

    body = RunCreate(input=_input_text(payload), mode="background", trigger_source="webhook")
    run = await run_store.create_run(
        db, agent, body.input, mode="background", trigger_source="webhook",
    )
    schedule(db, lambda: _run_background(db, agent, run, body, None), job=run_queue.descriptor("agent_run", run["id"], agent.get("workspace_id"), run_queue.run_payload(body)))
    return {"status": "accepted", "run_id": str(run["id"]), "target_type": "agent",
            "target_id": str(agent["id"])}


async def _start_team_run(db: AnyDB, team: dict, payload: Any) -> dict:
    """Start a team run in the background, the way the runs API does."""
    from app.api.teams import TeamRunCreate, _get_supervisor_agent, _run_team_background
    from app.services import run_store
    from app.services.execution_engine import schedule

    supervisor = await _get_supervisor_agent(db, team)
    body = TeamRunCreate(input=_input_text(payload), mode="background", trigger_source="webhook")
    run = await run_store.create_run(
        db, supervisor, body.input,
        team_id=str(team["id"]), trigger_source="webhook",
    )
    schedule(db, lambda: _run_team_background(db, team, run, body, None), job=run_queue.descriptor("team_run", run["id"], team.get("workspace_id"), run_queue.run_payload(body)))
    return {"status": "accepted", "run_id": str(run["id"]), "target_type": "team",
            "target_id": str(team["id"])}


async def _start_orchestrator_run(db: AnyDB, orchestrator: dict, payload: Any) -> dict:
    """Start an orchestrator run in the background, the way the runs API does."""
    from app.api.orchestrators import (
        OrchestratorRunCreate,
        _get_run_agent,
        _run_orchestrator_background,
    )
    from app.services import run_store
    from app.services.execution_engine import schedule

    run_agent = await _get_run_agent(db, orchestrator)
    body = OrchestratorRunCreate(input=_input_text(payload), mode="background", trigger_source="webhook")
    run = await run_store.create_run(
        db, run_agent, body.input,
        orchestrator_id=str(orchestrator["id"]), trigger_source="webhook",
    )
    schedule(db, lambda: _run_orchestrator_background(db, orchestrator, run, body, None), job=run_queue.descriptor("orchestrator_run", run["id"], orchestrator.get("workspace_id"), run_queue.run_payload(body)))
    return {"status": "accepted", "run_id": str(run["id"]), "target_type": "orchestrator",
            "target_id": str(orchestrator["id"])}


async def _start_run_target(db: AnyDB, target_type: str, target_id: str, payload: Any) -> dict:
    """Start the run a token targets. Unknown or deleted target: 404."""
    if target_type == "agent":
        from app.services import agent_service

        agent = await agent_service.get_agent_by_id(db, target_id)
        if agent is None or agent.get("deleted_at"):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Webhook not found")
        return await _start_agent_run(db, agent, payload)
    if target_type == "team":
        from app.services import agent_team_service

        team = await agent_team_service.get_team_by_id(db, target_id)
        if team is None or team.get("deleted_at"):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Webhook not found")
        return await _start_team_run(db, team, payload)
    if target_type == "orchestrator":
        from app.services import orchestrator_service

        orchestrator = await orchestrator_service.get_orchestrator_by_id(db, target_id)
        if orchestrator is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Webhook not found")
        return await _start_orchestrator_run(db, orchestrator, payload)
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Webhook not found")


@router.post("/{token}", status_code=status.HTTP_202_ACCEPTED)
async def trigger_webhook(
    request: Request,
    token: str,
    payload: Any = Body(default=None),
    test: bool = Query(False, description="Test path: test execution, works for drafts"),
    db: AnyDB = Depends(get_db),
):
    """Fire an inbound webhook: start a workflow execution or a run. Returns 202."""
    # Resolve the token first: a rotated-out token 404s even when its
    # payload was delivered before, so the dedupe check below can never
    # resurrect it.
    token_row = inbound_webhooks.find_token(db, token)
    workflow = None
    if token_row is not None and token_row.get("target_type") == "workflow":
        workflow = await workflow_service.get_workflow_by_id(db, str(token_row["target_id"]))
        if workflow is None:
            token_row = None
    elif token_row is None:
        # Legacy workflow tokens live on the workflow row only.
        workflow = await workflow_service.find_workflow_by_webhook_token(
            db, token, include_draft=test,
        )
    if token_row is None and workflow is None:
        _log_delivery(
            db, "", "unknown", inbound_webhooks.dedupe_key(token, payload),
            payload, status.HTTP_404_NOT_FOUND, error="Webhook not found",
        )
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Webhook not found")

    target_type = token_row["target_type"] if token_row is not None else "workflow"
    target_id = str(token_row["target_id"]) if token_row is not None else str(workflow["id"])
    workspace_id = str(
        (token_row or {}).get("workspace_id") or workflow.get("workspace_id") or ""
    )
    delivery_id = (
        request.headers.get("x-github-delivery")
        or request.headers.get("idempotency-key")
        or request.headers.get("x-delivery-id")
    )
    dedupe = inbound_webhooks.dedupe_key(token, payload, test=test, delivery_id=delivery_id)
    # Claim before start: concurrent identical deliveries race here,
    # only the claim winner runs the target.
    import time as _time
    from app.core.collections import IDEMPOTENCY_KEYS
    from app.core.db import stamp as _stamp
    claim_id = f"webhook:{dedupe}:{int(_time.time() // 300)}"
    if not db.set_if_absent(IDEMPOTENCY_KEYS, claim_id, _stamp({"id": claim_id, "status": "started"})):
        prior = inbound_webhooks.find_recent_delivery(db, dedupe)
        if prior is not None:
            try:
                response = json.loads(prior.get("response_body") or "{}")
            except json.JSONDecodeError:
                response = {}
            response = dict(response)
            response["deduped"] = True
            return response
        return {"deduped": True, "status": "in_progress"}

    # Replay inside the window: answer from the first delivery record.
    prior = inbound_webhooks.find_recent_delivery(db, dedupe)
    if prior is not None:
        try:
            response = json.loads(prior.get("response_body") or "{}")
        except json.JSONDecodeError:
            response = {}
        response = dict(response)
        response["deduped"] = True
        return response

    if target_type == "workflow":
        if workflow is None:
            workflow = await workflow_service.get_workflow_by_id(db, target_id)
        if workflow is None or workflow.get("deleted_at"):
            _log_delivery(db, workspace_id, target_id, dedupe, payload,
                          status.HTTP_404_NOT_FOUND, error="Webhook not found")
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Webhook not found")
        # The production path only fires ACTIVE workflows; the test
        # path passes include_draft, so a draft answers 404 here.
        if not test and workflow.get("status") != "active":
            _log_delivery(db, workspace_id, target_id, dedupe, payload,
                          status.HTTP_404_NOT_FOUND, error="Webhook not found")
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Webhook not found")
        try:
            execution = await workflow_service.create_execution(
                db,
                workflow,
                input_data=payload if isinstance(payload, dict) else {"payload": payload},
                triggered_by="webhook",
                trigger_source="webhook",
                is_test=test,
            )
            execution = await workflow_service.start_execution(db, execution)

            from app.services.execution_engine import run_workflow_execution, schedule
            schedule(db, lambda: run_workflow_execution(db, str(execution["id"])), job=run_queue.descriptor("workflow_execution", execution["id"], workflow.get("workspace_id")))

            response = {
                "status": "accepted",
                "execution_id": execution["id"],
                "workflow_id": workflow["id"],
                "workflow_name": workflow.get("name"),
                "is_test": bool(test),
            }
            _log_delivery(db, workspace_id, target_id, dedupe, payload,
                          status.HTTP_202_ACCEPTED, response=response)
            return response
        except workflow_service.WorkflowError as e:
            _log_delivery(db, workspace_id, target_id, dedupe, payload,
                          e.status_code, error=e.message)
            raise HTTPException(status_code=e.status_code, detail=e.message)

    try:
        response = await _start_run_target(db, target_type, target_id, payload)
    except HTTPException as exc:
        _log_delivery(db, workspace_id, target_id, dedupe, payload,
                      exc.status_code, error=str(exc.detail))
        raise
    _log_delivery(db, workspace_id, target_id, dedupe, payload,
                  status.HTTP_202_ACCEPTED, response=response)
    return response
