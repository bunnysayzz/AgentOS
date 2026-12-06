"""Public workflow form trigger.

A form-triggered workflow gets a hosted form page at
``/workflows/{id}/form`` (frontend) backed by these two endpoints.
No login is needed to view or submit the form - the workflow id is
an unguessable UUID, and the page never shows workflow internals
(no DAG, no webhook token, no workspace id).

Publish arms the form: the page renders for drafts too (so the owner
can preview it), but a submission to a draft answers 404, exactly
like the webhook production path. Submissions are rate-limited to
10 per minute per IP so a public form cannot be used to burn budget.
"""

from fastapi import APIRouter, Body, Depends, HTTPException, Request, status

from app.core.database import get_db
from app.core.db import FirestoreDB
from app.core.rate_limit import check_scoped_limit
from app.models.workflow import WorkflowStatus
from app.services import workflow_service

router = APIRouter(prefix="/workflows", tags=["Workflow Forms"])

FORM_SUBMITS_PER_MINUTE = 10


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _public_fields(workflow: dict) -> list[dict]:
    """The form fields, sanitized: name/type/required/options only."""
    cfg = workflow.get("trigger_config") or {}
    fields = []
    for field in cfg.get("fields") or []:
        if not isinstance(field, dict):
            continue
        out: dict = {
            "name": str(field.get("name") or ""),
            "type": str(field.get("type") or "text").lower(),
            "required": bool(field.get("required", False)),
        }
        if out["type"] == "select":
            out["options"] = [str(o) for o in field.get("options") or []]
        fields.append(out)
    return fields


def _validate_values(fields: list[dict], values: dict) -> dict:
    """Check the submitted values against the field definitions.

    Returns the cleaned values (numbers as numbers, checkbox as bool).
    Raises WorkflowError (400) naming the first bad field.
    """
    cleaned: dict = {}
    for field in fields:
        name = field["name"]
        ftype = field["type"]
        raw = values.get(name)
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            if field["required"]:
                raise workflow_service.WorkflowError(f"field '{name}' is required")
            continue
        if ftype == "number":
            if isinstance(raw, bool):
                raise workflow_service.WorkflowError(f"field '{name}' must be a number")
            if isinstance(raw, (int, float)):
                cleaned[name] = raw
            elif isinstance(raw, str):
                try:
                    cleaned[name] = float(raw) if "." in raw.strip() else int(raw.strip())
                except ValueError:
                    raise workflow_service.WorkflowError(f"field '{name}' must be a number")
            else:
                raise workflow_service.WorkflowError(f"field '{name}' must be a number")
        elif ftype == "email":
            if not isinstance(raw, str) or "@" not in raw:
                raise workflow_service.WorkflowError(f"field '{name}' must be an email address")
            cleaned[name] = raw.strip()
        elif ftype == "select":
            if str(raw) not in (field.get("options") or []):
                raise workflow_service.WorkflowError(
                    f"field '{name}' must be one of: {', '.join(field.get('options') or [])}"
                )
            cleaned[name] = str(raw)
        elif ftype == "checkbox":
            if isinstance(raw, bool):
                cleaned[name] = raw
            elif isinstance(raw, str) and raw.lower() in ("true", "false"):
                cleaned[name] = raw.lower() == "true"
            else:
                raise workflow_service.WorkflowError(f"field '{name}' must be true or false")
        else:  # text, textarea
            cleaned[name] = str(raw)
    return cleaned


async def _form_workflow_or_404(db: FirestoreDB, workflow_id: str) -> dict:
    workflow = await workflow_service.get_workflow_by_id(db, workflow_id)
    if workflow is None or (workflow.get("trigger_type") or "") != "form":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Form not found")
    return workflow


@router.get("/{workflow_id}/form")
async def get_workflow_form(
    workflow_id: str,
    db: FirestoreDB = Depends(get_db),
):
    """Public form definition: workflow name + fields. Nothing else."""
    workflow = await _form_workflow_or_404(db, workflow_id)
    return {
        "workflow_id": workflow["id"],
        "workflow_name": workflow.get("name"),
        "fields": _public_fields(workflow),
    }


@router.post("/{workflow_id}/form/submit", status_code=status.HTTP_202_ACCEPTED)
async def submit_workflow_form(
    workflow_id: str,
    request: Request,
    body: dict | None = Body(default=None),
    db: FirestoreDB = Depends(get_db),
):
    """Submit the public form: starts an execution with the field
    values as ``trigger.<field>``. Only a published (ACTIVE) workflow
    accepts submissions.
    """
    if not check_scoped_limit(f"form:{_client_ip(request)}", FORM_SUBMITS_PER_MINUTE):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Too many submissions. Limit is {FORM_SUBMITS_PER_MINUTE} per minute.",
            headers={"Retry-After": "60"},
        )
    workflow = await _form_workflow_or_404(db, workflow_id)
    if workflow.get("status") != WorkflowStatus.ACTIVE.value:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Form not found")
    values = (body or {}).get("values")
    if values is None:
        values = body or {}
    if not isinstance(values, dict):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="values must be an object")
    try:
        cleaned = _validate_values(_public_fields(workflow), values)
    except workflow_service.WorkflowError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=e.message)
    try:
        execution = await workflow_service.create_execution(
            db,
            workflow,
            input_data={"trigger": cleaned},
            triggered_by="form",
            trigger_source="form",
        )
        execution = await workflow_service.start_execution(db, execution)
        from app.services.execution_engine import run_workflow_execution, schedule
        schedule(db, lambda: run_workflow_execution(db, str(execution["id"])))
        return {
            "status": "accepted",
            "execution_id": execution["id"],
            "workflow_id": workflow["id"],
            "workflow_name": workflow.get("name"),
        }
    except workflow_service.WorkflowError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
