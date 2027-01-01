"""Batch 15 (#502) quality API: annotation queue, trace to dataset,
online eval settings, alert rules.

Internal same-origin REST like every workspace route. Reads need
workspace membership, annotation and dataset writes need Member+,
spending and alert configuration need Admin+. Guests and viewers
cannot annotate: the role check is server side, not a hidden button.
"""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from app.api.deps import get_current_user
from app.api.workspaces import workspace_access
from app.core.database import get_db
from app.core.db import AnyDB
from app.core.enums import MembershipRole
from app.core.rows import UserRow, WorkspaceRow
from app.services import eval_service, quality_service, run_store

router = APIRouter(
    prefix="/workspaces/{workspace_id}/quality",
    tags=["Quality"],
)


def _raise(exc: quality_service.QualityError):
    raise HTTPException(status_code=exc.status_code, detail=exc.message)


def _user_name(user: UserRow) -> str | None:
    return user.get("full_name") or user.get("username") or user.get("email")


class AssignAnnotation(BaseModel):
    assignee_id: str = Field(..., min_length=1, max_length=128)
    assignee_name: str | None = Field(None, max_length=256)


class AnnotateRun(BaseModel):
    verdict: str = Field(..., pattern="^(up|down)$")
    note: str | None = Field(None, max_length=2000)


class DatasetCase(BaseModel):
    suite_id: str | None = None
    # Edited prefill. None keeps the run input/output as shown in
    # the preview; secrets are stripped server side either way.
    input: str | None = Field(None, max_length=20000)
    expected_output: str | None = Field(None, max_length=20000)


class PairwisePreference(BaseModel):
    left_run_id: str = Field(..., min_length=1, max_length=128)
    right_run_id: str = Field(..., min_length=1, max_length=128)
    winner: str = Field(..., pattern="^(left|right|tie)$")
    note: str | None = Field(None, max_length=2000)


class PromptExperimentCreate(BaseModel):
    prompt_id: str = Field(..., min_length=1, max_length=128)
    agent_id: str = Field(..., min_length=1, max_length=128)
    suite_id: str = Field(..., min_length=1, max_length=128)
    model_name: str | None = Field(None, max_length=128)


class OnlineEvalSettings(BaseModel):
    enabled: bool | None = None
    thread_enabled: bool | None = None
    sample_percent: int | None = Field(None, ge=0, le=100)
    daily_budget_usd: float | None = Field(None, ge=0, le=10000)
    model_name: str | None = Field(None, max_length=128)


class AlertRuleCreate(BaseModel):
    name: str | None = Field(None, max_length=256)
    metric: str = Field(..., pattern="^(cost_per_day|error_rate|failed_runs)$")
    threshold: float = Field(..., gt=0)
    window_hours: int = Field(24, ge=1, le=720)
    channel: str = Field("slack", pattern="^(slack|webhook)$")
    webhook_url: str | None = Field(None, max_length=2048)
    enabled: bool = True


class AlertRuleEnabled(BaseModel):
    enabled: bool


@router.get("/summary")
async def get_summary(
    workspace: WorkspaceRow = Depends(workspace_access()),
    db: AnyDB = Depends(get_db),
):
    """Dashboard block: pending annotations, online eval, alerts."""
    return quality_service.quality_summary(db, str(workspace.id))


# ─── Annotation queue ────────────────────────────────────────


@router.get("/annotations")
async def list_annotations(
    assignee_id: str | None = Query(None),
    include_done: bool = Query(False),
    workspace: WorkspaceRow = Depends(workspace_access()),
    db: AnyDB = Depends(get_db),
):
    return quality_service.annotation_queue(
        db, str(workspace.id), assignee_id=assignee_id,
        include_done=include_done,
    )


@router.post("/runs/{run_id}/assign")
async def assign_annotation(
    run_id: UUID,
    body: AssignAnnotation,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """Assign a completed run to a reviewer (Member+)."""
    try:
        return quality_service.assign_annotation(
            db, str(workspace.id), str(run_id),
            assignee_id=body.assignee_id,
            assignee_name=body.assignee_name,
            assigned_by=str(current_user.get("id") or ""),
        )
    except quality_service.QualityError as exc:
        _raise(exc)


@router.post("/runs/{run_id}/annotate")
async def annotate_run(
    run_id: UUID,
    body: AnnotateRun,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """Thumbs up/down plus note on a completed run (Member+).

    Guests and viewers are refused by the role check above.
    """
    try:
        return quality_service.annotate_run(
            db, str(workspace.id), str(run_id),
            verdict=body.verdict, note=body.note,
            annotated_by=str(current_user.get("id") or ""),
            annotated_by_name=_user_name(current_user),
        )
    except quality_service.QualityError as exc:
        _raise(exc)


# ─── Trace to dataset ────────────────────────────────────────


@router.get("/runs/{run_id}/dataset-preview")
async def dataset_preview(
    run_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access()),
    db: AnyDB = Depends(get_db),
):
    """Editable prefill for a dataset case, secrets stripped."""
    try:
        return quality_service.dataset_preview(db, str(workspace.id), str(run_id))
    except quality_service.QualityError as exc:
        _raise(exc)


@router.post("/runs/{run_id}/dataset-case", status_code=status.HTTP_201_CREATED)
async def create_dataset_case(
    run_id: UUID,
    body: DatasetCase,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    db: AnyDB = Depends(get_db),
):
    """Save this run as an eval dataset case (Member+).

    Works for completed and failed runs. The edited input and
    expected output land as sent, minus stripped secrets.
    """
    run = await run_store.get_run(db, str(run_id))
    if run is None or str(run.get("workspace_id") or "") != str(workspace.id):
        raise HTTPException(status_code=404, detail="Run not found")
    if run.get("status") not in ("completed", "failed"):
        raise HTTPException(
            status_code=400,
            detail="Only a completed or failed run can become a dataset case",
        )
    if not run.get("tool_calls"):
        steps = await run_store.list_steps(db, str(run["id"]))
        run = {**run, "tool_calls": [
            {"tool": st.get("tool_name"), "ok": st.get("status") == "completed"}
            for st in steps
            if st.get("kind") in ("tool", "handoff") and st.get("tool_name")
        ]}
    try:
        return eval_service.create_case_from_run(
            db, str(workspace.id), run,
            suite_id=body.suite_id,
            expected_output=body.expected_output,
            input_text=body.input,
        )
    except Exception as exc:
        raise HTTPException(status_code=404, detail="Suite not found") from exc


# ─── Online eval sampling ────────────────────────────────────


@router.get("/online-eval")
async def get_online_eval(
    workspace: WorkspaceRow = Depends(workspace_access()),
    db: AnyDB = Depends(get_db),
):
    settings = quality_service.get_quality_settings(db, str(workspace.id))
    return {
        "settings": settings["online_eval"],
        "summary": quality_service.online_eval_summary(db, str(workspace.id)),
    }


@router.put("/online-eval")
async def update_online_eval(
    body: OnlineEvalSettings,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.ADMIN)
    ),
    db: AnyDB = Depends(get_db),
):
    """Sampling settings (Admin+, it spends judge budget)."""
    if workspace.get("is_demo"):
        raise HTTPException(
            status_code=403,
            detail="Online evals never run in the guest demo workspace",
        )
    updated = quality_service.update_online_eval_settings(
        db, str(workspace.id), body.model_dump(exclude_unset=True),
    )
    return {
        "settings": updated,
        "summary": quality_service.online_eval_summary(db, str(workspace.id)),
    }


# ─── Alert rules ─────────────────────────────────────────────


@router.get("/alert-rules")
async def list_alert_rules(
    workspace: WorkspaceRow = Depends(workspace_access()),
    db: AnyDB = Depends(get_db),
):
    settings = quality_service.get_quality_settings(db, str(workspace.id))
    return [
        quality_service.public_alert_rule(rule)
        for rule in settings["alert_rules"]
    ]


@router.post("/alert-rules", status_code=status.HTTP_201_CREATED)
async def create_alert_rule(
    body: AlertRuleCreate,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.ADMIN)
    ),
    db: AnyDB = Depends(get_db),
):
    try:
        return quality_service.create_alert_rule(
            db, str(workspace.id), body.model_dump()
        )
    except quality_service.QualityError as exc:
        _raise(exc)


@router.patch("/alert-rules/{rule_id}")
async def set_alert_rule_enabled(
    rule_id: str,
    body: AlertRuleEnabled,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.ADMIN)
    ),
    db: AnyDB = Depends(get_db),
):
    try:
        return quality_service.set_alert_rule_enabled(
            db, str(workspace.id), rule_id, body.enabled
        )
    except quality_service.QualityError as exc:
        _raise(exc)


@router.delete("/alert-rules/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_alert_rule(
    rule_id: str,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.ADMIN)
    ),
    db: AnyDB = Depends(get_db),
):
    if not quality_service.delete_alert_rule(db, str(workspace.id), rule_id):
        raise HTTPException(status_code=404, detail="Alert rule not found")


@router.post("/alert-rules/{rule_id}/test")
async def test_alert_rule(
    rule_id: str,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.ADMIN)
    ),
    db: AnyDB = Depends(get_db),
):
    """Send a test alert through the rule channel now (Admin+)."""
    try:
        return await quality_service.send_test_alert(db, str(workspace.id), rule_id)
    except quality_service.QualityError as exc:
        _raise(exc)


@router.post("/alert-rules/evaluate")
async def evaluate_alert_rules(
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.ADMIN)
    ),
    db: AnyDB = Depends(get_db),
):
    """Check every enabled rule now; deduped per incident day."""
    return await quality_service.evaluate_alert_rules(db, str(workspace.id))


# ─── Batch 16 (#539) ─────────────────────────────────────────


@router.get("/pairwise")
async def get_pairwise(
    workspace: WorkspaceRow = Depends(workspace_access()),
    db: AnyDB = Depends(get_db),
):
    """Same-agent run pairs awaiting a preference, plus stored ones."""
    return quality_service.pairwise_queue(db, str(workspace.id))


@router.post("/pairwise", status_code=status.HTTP_201_CREATED)
async def create_pairwise(
    body: PairwisePreference,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """Record the better of two same-agent runs (Member+)."""
    try:
        return quality_service.record_pairwise_preference(
            db, str(workspace.id),
            left_run_id=body.left_run_id,
            right_run_id=body.right_run_id,
            winner=body.winner, note=body.note,
            reviewed_by=str(current_user.get("id") or ""),
            reviewed_by_name=_user_name(current_user),
        )
    except quality_service.QualityError as exc:
        _raise(exc)


@router.get("/thread-evals")
async def get_thread_evals(
    workspace: WorkspaceRow = Depends(workspace_access()),
    db: AnyDB = Depends(get_db),
):
    """Scored chat sessions: runs sharing one session_id, judged whole."""
    return quality_service.thread_eval_list(db, str(workspace.id))


@router.get("/score-analytics")
async def get_score_analytics(
    days: int = Query(30, ge=1, le=365),
    workspace: WorkspaceRow = Depends(workspace_access()),
    db: AnyDB = Depends(get_db),
):
    """Annotation and judge score trends per agent over time."""
    return quality_service.score_analytics(db, str(workspace.id), days=days)


@router.get("/prompt-experiments")
async def list_prompt_experiments(
    workspace: WorkspaceRow = Depends(workspace_access()),
    db: AnyDB = Depends(get_db),
):
    return quality_service.list_prompt_experiments(db, str(workspace.id))


@router.post("/prompt-experiments", status_code=status.HTTP_201_CREATED)
async def create_prompt_experiment(
    body: PromptExperimentCreate,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """Run staging vs production over a suite (Member+).

    Spends real model budget on both arms, so the guest demo is
    refused before anything runs.
    """
    if workspace.get("is_demo"):
        raise HTTPException(
            status_code=403,
            detail="Prompt experiments never run in the guest demo workspace",
        )
    try:
        return await quality_service.run_prompt_experiment(
            db, str(workspace.id),
            prompt_id=body.prompt_id,
            agent_id=body.agent_id,
            suite_id=body.suite_id,
            model_name=body.model_name,
            created_by=str(current_user.get("id") or ""),
        )
    except quality_service.QualityError as exc:
        _raise(exc)
