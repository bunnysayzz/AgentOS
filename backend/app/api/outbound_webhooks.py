"""Outbound webhook subscription API endpoints."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.api.deps import get_current_active_user
from app.api.workspaces import require_workspace_access
from app.core.db import FirestoreDB
from app.core.database import get_db
from app.services import outbound_webhooks
from app.services.workspace_service import get_workspace_membership

router = APIRouter(prefix="/workspaces/{workspace_id}/webhook-subscriptions", tags=["webhook-subscriptions"])


class SubscriptionCreate(BaseModel):
    url: str = Field(..., max_length=2048, description="HTTPS URL to POST events to")
    events: list[str] = Field(..., description="Events to subscribe to: run.completed, run.failed, budget_alert")


async def _require_admin(db: FirestoreDB, workspace_id: str, current_user: dict) -> None:
    membership = await get_workspace_membership(db, current_user["id"], workspace_id)
    if not membership or membership.get("role") not in ("owner", "admin"):
        raise HTTPException(status_code=403, detail="Only workspace owners and admins can manage webhook subscriptions")


@router.post("", status_code=201)
async def create_subscription(
    workspace_id: str,
    sub_in: SubscriptionCreate,
    db: FirestoreDB = Depends(get_db),
    current_user: dict = Depends(get_current_active_user),
):
    """Subscribe a URL to run events. The signing secret is returned once, here only."""
    workspace = await require_workspace_access(db, current_user, workspace_id, required_scope="write")
    await _require_admin(db, workspace["id"], current_user)
    try:
        sub = outbound_webhooks.create_subscription(
            db, workspace["id"], sub_in.url, sub_in.events, created_by=current_user["id"]
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return sub


@router.get("")
async def list_subscriptions(
    workspace_id: str,
    db: FirestoreDB = Depends(get_db),
    current_user: dict = Depends(get_current_active_user),
):
    """List subscriptions. Secrets are never returned after creation."""
    workspace = await require_workspace_access(db, current_user, workspace_id, required_scope="read")
    return outbound_webhooks.list_subscriptions(db, workspace["id"])


@router.get("/{subscription_id}")
async def get_subscription(
    workspace_id: str,
    subscription_id: str,
    db: FirestoreDB = Depends(get_db),
    current_user: dict = Depends(get_current_active_user),
):
    """Get one subscription. The secret is never returned after creation."""
    workspace = await require_workspace_access(db, current_user, workspace_id, required_scope="read")
    sub = outbound_webhooks.get_subscription(db, subscription_id)
    if sub is None or sub.get("workspace_id") != workspace["id"]:
        raise HTTPException(status_code=404, detail="Subscription not found")
    return sub


@router.delete("/{subscription_id}")
async def delete_subscription(
    workspace_id: str,
    subscription_id: str,
    db: FirestoreDB = Depends(get_db),
    current_user: dict = Depends(get_current_active_user),
):
    """Delete a subscription. Its deliveries stay in the log."""
    workspace = await require_workspace_access(db, current_user, workspace_id, required_scope="write")
    await _require_admin(db, workspace["id"], current_user)
    sub = outbound_webhooks.get_subscription(db, subscription_id)
    if sub is None or sub.get("workspace_id") != workspace["id"]:
        raise HTTPException(status_code=404, detail="Subscription not found")
    outbound_webhooks.delete_subscription(db, subscription_id)
    return {"deleted": True}


@router.post("/{subscription_id}/rotate")
async def rotate_secret(
    workspace_id: str,
    subscription_id: str,
    db: FirestoreDB = Depends(get_db),
    current_user: dict = Depends(get_current_active_user),
):
    """Issue a new signing secret. Returned once, here only."""
    workspace = await require_workspace_access(db, current_user, workspace_id, required_scope="write")
    await _require_admin(db, workspace["id"], current_user)
    sub = outbound_webhooks.get_subscription(db, subscription_id)
    if sub is None or sub.get("workspace_id") != workspace["id"]:
        raise HTTPException(status_code=404, detail="Subscription not found")
    return outbound_webhooks.rotate_secret(db, subscription_id)


@router.get("/deliveries/list")
async def list_deliveries(
    workspace_id: str,
    subscription_id: str | None = None,
    status: str | None = None,
    limit: int = 50,
    db: FirestoreDB = Depends(get_db),
    current_user: dict = Depends(get_current_active_user),
):
    """Delivery log for the workspace, newest first."""
    workspace = await require_workspace_access(db, current_user, workspace_id, required_scope="read")
    return outbound_webhooks.list_deliveries(db, workspace["id"], subscription_id, status, limit)


@router.post("/deliveries/{delivery_id}/retry")
async def retry_delivery(
    workspace_id: str,
    delivery_id: str,
    db: FirestoreDB = Depends(get_db),
    current_user: dict = Depends(get_current_active_user),
):
    """Retry one failed delivery now."""
    workspace = await require_workspace_access(db, current_user, workspace_id, required_scope="write")
    await _require_admin(db, workspace["id"], current_user)
    delivery = db.get(outbound_webhooks.DELIVERIES, delivery_id)
    if delivery is None or delivery.get("workspace_id") != workspace["id"]:
        raise HTTPException(status_code=404, detail="Delivery not found")
    return await outbound_webhooks.retry_delivery(db, delivery_id)


@router.post("/deliveries/retry-failed")
async def retry_failed(
    workspace_id: str,
    db: FirestoreDB = Depends(get_db),
    current_user: dict = Depends(get_current_active_user),
):
    """Retry every failed delivery in the workspace whose backoff has elapsed."""
    workspace = await require_workspace_access(db, current_user, workspace_id, required_scope="write")
    await _require_admin(db, workspace["id"], current_user)
    return await outbound_webhooks.retry_failed_deliveries(db, workspace["id"])
