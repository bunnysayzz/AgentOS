"""Approvals inbox: every parked decision in one workspace list (#426).

Approvals used to live only where they parked: connector writes on
the Connectors page, agent runs in the playground or run inspector,
workflow gates on the canvas. Miss the surface and the decision sat
unseen. This endpoint aggregates the three pending sources for one
workspace so the Approvals page (and its sidebar badge) can show
them together:

- connector write approvals still pending
  (``connector_approval_service.list_approvals``),
- agent, team and orchestrator runs parked at ``awaiting_approval``
  (or ``paused`` with a pending approval on the row),
- workflow executions waiting at an approval gate
  (``awaiting_approval``).

Read-only on purpose. Deciding reuses the existing endpoints, so
four-eyes, approval-id binding and audit stay exactly as they are:
connector approve/reject, run continue with a decision, and the
workflow execution approve endpoint. Nothing here weakens or
duplicates those checks.

Member+ on the workspace, like the connector approvals list it
includes. Guests never get in: there is no demo read path here,
pending params and tool args are workspace-private.
"""

from fastapi import APIRouter, Depends

from app.api.workspaces import workspace_access
from app.core.collections import RUNS, WORKFLOW_EXECUTIONS, WORKFLOWS
from app.core.database import get_db
from app.core.db import AnyDB
from app.core.enums import MembershipRole
from app.core.rows import WorkspaceRow
from app.services import connector_approval_service, guardrails, run_store

router = APIRouter(
    prefix="/workspaces/{workspace_id}/approvals",
    tags=["Approvals"],
)

def _pending_detail(pending: dict | None) -> dict:
    """The reviewable slice of a parked tool call, args redacted."""
    pending = pending or {}
    args = pending.get("args_redacted")
    if not isinstance(args, dict):
        args = guardrails.redact_args(pending.get("args") or {})
    return {
        "approval_id": pending.get("approval_id"),
        "tool": pending.get("tool"),
        "args": args,
        "reason": pending.get("reason"),
        "requested_at": pending.get("requested_at"),
        "expires_at": pending.get("expires_at"),
        "stale_reasons": pending.get("stale_reasons") or [],
    }


def _run_kind(run: dict) -> tuple[str, str | None]:
    if run.get("team_id"):
        return "team", str(run["team_id"])
    if run.get("orchestrator_id"):
        return "orchestrator", str(run["orchestrator_id"])
    return "agent", str(run["agent_id"]) if run.get("agent_id") else None


def _connector_items(db: AnyDB, workspace_id: str) -> list[dict]:
    items = []
    for row in connector_approval_service.list_approvals(
        db, workspace_id, status="pending"
    ):
        items.append(
            {
                "kind": "connector",
                "id": row["id"],
                "connector_id": row.get("connector_id"),
                "connection_id": row.get("connection_id"),
                "action_name": row.get("action_name"),
                "params": guardrails.redact_args(row.get("params") or {}),
                "requested_by": row.get("requested_by"),
                "created_at": row.get("created_at"),
                "expires_at": row.get("expires_at"),
            }
        )
    return items


def _workflow_items(
    db: AnyDB, workspace_id: str
) -> tuple[list[dict], set[str]]:
    """Waiting workflow executions, plus the parked run ids they own.

    Executions carry no workspace id, so scope goes through the
    workspace's workflows. A tool-level park also parks an agent run;
    that run id comes back in the owned set so the run list does not
    show the same decision twice (deciding the run directly would
    leave the workflow execution waiting forever).
    """
    items = []
    owned_run_ids: set[str] = set()
    workflows = [
        w
        for w in db.query(WORKFLOWS, "workspace_id", str(workspace_id))
        if not w.get("deleted_at")
    ]
    for workflow in workflows:
        rows = db.query(WORKFLOW_EXECUTIONS, "workflow_id", str(workflow["id"]))
        for execution in rows:
            if execution.get("status") != "awaiting_approval":
                continue
            if execution.get("deleted_at"):
                continue
            snapshot = execution.get("snapshot") or {}
            pending = None
            parked_run_id = snapshot.get("pending_agent_run_id")
            if parked_run_id:
                owned_run_ids.add(str(parked_run_id))
                parked = db.get(RUNS, str(parked_run_id))
                if parked is not None:
                    pending = parked.get("pending_approval")
            pending_tool = snapshot.get("pending_tool") or {}
            if pending is None and pending_tool:
                pending = {
                    "approval_id": pending_tool.get("approval_id"),
                    "tool": pending_tool.get("tool") or pending_tool.get("name"),
                    "args": pending_tool.get("args") or pending_tool.get("params"),
                    "reason": pending_tool.get("reason"),
                }
            items.append(
                {
                    "kind": "workflow",
                    "id": str(execution["id"]),
                    "workflow_id": str(workflow["id"]),
                    "workflow_name": workflow.get("name"),
                    "triggered_by": execution.get("triggered_by"),
                    "trigger_source": execution.get("trigger_source"),
                    "is_test": bool(execution.get("is_test")),
                    "created_at": execution.get("created_at"),
                    "started_at": execution.get("started_at"),
                    **_pending_detail(pending),
                }
            )
    return items, owned_run_ids


def _run_items(db: AnyDB, workspace_id: str, owned_run_ids: set[str]) -> list[dict]:
    rows = [
        r
        for r in db.query(RUNS, "workspace_id", str(workspace_id))
        if not r.get("deleted_at")
        and (
            r.get("status") == "awaiting_approval"
            or (r.get("status") == "paused" and r.get("pending_approval"))
        )
    ]
    by_id = {str(r["id"]): r for r in rows}
    items = []
    for run in rows:
        run_id = str(run["id"])
        if run_id in owned_run_ids:
            continue
        # A parked member run parks its team or orchestrator parent
        # too. The decision belongs to the parent continue endpoint,
        # which resumes the whole chain; listing the child as well
        # would offer a second, wrong place to decide.
        parent_id = str(run.get("parent_run_id") or "")
        if parent_id and parent_id in by_id:
            continue
        pending = run.get("pending_approval")
        if not pending:
            # Orchestrator parents park without their own pending
            # call; the parked child's call is what gets decided.
            resume = run.get("orchestrator_resume") or {}
            child_ids = [
                resume.get("parked_child_run_id"),
                *(resume.get("parked_child_run_ids") or []),
                *(run.get("child_run_ids") or []),
            ]
            for child_id in child_ids:
                child = by_id.get(str(child_id or "")) or (
                    db.get(RUNS, str(child_id)) if child_id else None
                )
                if child is not None and child.get("pending_approval"):
                    pending = child["pending_approval"]
                    break
        run_kind, target_id = _run_kind(run)
        items.append(
            {
                "kind": "run",
                "id": run_id,
                "run_kind": run_kind,
                "target_id": target_id,
                "agent_id": str(run["agent_id"]) if run.get("agent_id") else None,
                "agent_name": run_store.resolve_agent_name(db, run),
                "status": run.get("status"),
                "requested_by": run.get("user_id"),
                "trigger_source": run.get("trigger_source") or "manual",
                "created_at": run.get("created_at"),
                "started_at": run.get("started_at"),
                **_pending_detail(pending),
            }
        )
    return items


def list_pending_approvals(db: AnyDB, workspace_id: str) -> dict:
    """All pending approvals in one workspace, newest first per kind."""
    connector = _connector_items(db, workspace_id)
    workflow, owned_run_ids = _workflow_items(db, workspace_id)
    runs = _run_items(db, workspace_id, owned_run_ids)
    for group in (connector, workflow, runs):
        group.sort(key=lambda item: item.get("created_at") or "", reverse=True)
    counts = {
        "connector": len(connector),
        "run": len(runs),
        "workflow": len(workflow),
    }
    counts["total"] = sum(counts.values())
    return {
        "items": [*connector, *runs, *workflow],
        "counts": counts,
        "total": counts["total"],
    }


@router.get("")
@router.get("/")
async def list_approvals_inbox(
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    db: AnyDB = Depends(get_db),
):
    """Pending approvals across connectors, runs and workflows (Member+)."""
    return list_pending_approvals(db, str(workspace.id))
