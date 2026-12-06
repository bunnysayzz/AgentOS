"""Budget & cost alert API endpoints."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.api.deps import get_current_active_user
from app.api.workspaces import require_workspace_access
from app.core.db import FirestoreDB
from app.core.database import get_db
from app.services import budget_service

router = APIRouter(prefix="/workspaces/{workspace_id}/budget", tags=["budgets"])


class BudgetUpdate(BaseModel):
    monthly_limit_usd: float | None = Field(None, ge=0, description="Monthly spending cap (null = unlimited)")
    daily_limit_usd: float | None = Field(None, ge=0, description="Daily spending cap (null = unlimited)")
    alert_threshold_pct: int = Field(80, ge=1, le=100, description="Alert at this % of budget")
    hard_limit: bool = Field(False, description="Block calls when budget exceeded")
    # No alert_emails field: email alerts are not implemented (no SMTP
    # transport) and the Budget page no longer collects addresses.
    alert_webhook: str | None = Field(None, description="Webhook URL for alerts")
    # Monthly caps that bind one agent or one user only. Other agents
    # and users keep running when one of them hits its cap.
    per_agent_limits: dict[str, float] | None = Field(None, description="Monthly cap per agent id (USD)")
    per_user_limits: dict[str, float] | None = Field(None, description="Monthly cap per user id (USD)")


@router.get("")
async def get_budget(
    workspace_id: str,
    db: FirestoreDB = Depends(get_db),
    current_user: dict = Depends(get_current_active_user),
):
    """Get budget settings and current usage for a workspace.

    Signed-in non-members can read the public demo workspace's budget,
    the same guest-readable rule the other read endpoints use for the
    demo: the demo workspace has no real members (its only member is
    the synthetic demo owner), so the strict membership check 403d
    everyone and the Budget page showed "No budget configured" for a
    workspace that carries a $25/$5 hard cap. Unauthenticated callers
    still get 401 here, and PATCH keeps the strict membership plus
    owner/admin check below.
    """
    workspace = await require_workspace_access(
        db, current_user, workspace_id, allow_demo_read=True, required_scope="read"
    )
    return await budget_service.check_budget_and_notify(db, workspace["id"])


@router.patch("")
async def update_budget(
    workspace_id: str,
    budget_in: BudgetUpdate,
    db: FirestoreDB = Depends(get_db),
    current_user: dict = Depends(get_current_active_user),
):
    """Update budget settings for a workspace."""
    workspace = await require_workspace_access(db, current_user, workspace_id, required_scope="write")
    # Only owner/admin can change budget
    from app.services.workspace_service import get_workspace_membership
    membership = await get_workspace_membership(db, current_user["id"], workspace["id"])
    if not membership or membership.get("role") not in ("owner", "admin"):
        raise HTTPException(status_code=403, detail="Only workspace owners and admins can change budget settings")
    
    updated = budget_service.update_budget_settings(db, workspace["id"], budget_in.model_dump(exclude_unset=True))
    return updated


@router.get("/costs")
async def get_costs(
    workspace_id: str,
    period: str = "monthly",
    db: FirestoreDB = Depends(get_db),
    current_user: dict = Depends(get_current_active_user),
):
    """Get cost breakdown for a workspace by period (monthly/daily/30d)."""
    workspace = await require_workspace_access(db, current_user, workspace_id, required_scope="read")
    return budget_service.get_period_costs(db, workspace["id"], period)


@router.get("/costs/breakdown")
async def get_cost_breakdown(
    workspace_id: str,
    period: str = "monthly",
    db: FirestoreDB = Depends(get_db),
    current_user: dict = Depends(get_current_active_user),
):
    """Cost breakdown by agent and by user, from the llm_calls ledger."""
    workspace = await require_workspace_access(db, current_user, workspace_id, required_scope="read")
    return budget_service.get_cost_breakdown(db, workspace["id"], period)
