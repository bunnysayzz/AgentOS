"""Hosted free tier caps API (#542, phase 1).

- ``GET /hosted/usage`` (signed-in): the caller's own free-credit
  usage and caps. There is no user parameter: nobody can read
  another user's usage here.
- ``GET /admin/hosted-caps`` (superuser): switches, global caps,
  plan caps and per-user overrides, plus this month's platform
  spend against the global cap.
- ``PATCH /admin/hosted-caps`` (superuser): edit any of it live, no
  redeploy. Every change is audit-logged with the changed field
  names and values; caps are not secrets and no secret value ever
  passes through this router.

Workspace admins are not operators: ``require_superuser`` is the
only gate, so a workspace Admin or Owner who is not a superuser
gets 403 like everyone else.
"""

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from app.api.admin import _audit
from app.api.deps import get_current_active_user, require_superuser
from app.core.database import get_db
from app.core.db import AnyDB
from app.core.rows import UserRow
from app.services import hosted_caps

router = APIRouter(tags=["Hosted"])


class HostedCapsPatch(BaseModel):
    switches: dict | None = None
    global_caps: dict | None = None
    plan_caps: dict | None = None
    user_overrides: dict | None = None


def _admin_view(db: AnyDB) -> dict:
    caps = hosted_caps.get_caps(db)
    held = hosted_caps.held_hosted_reservations(db)
    return {
        **caps,
        "global_usage": {
            "spent_usd": hosted_caps.platform_spend(db, "monthly"),
            "held_reserved_usd": round(
                sum(float(r.get("amount_usd") or 0.0) for r in held), 8
            ),
            "cap_usd": caps["global_caps"]["monthly_spend_usd"],
            "resets_at": hosted_caps.reset_at("monthly"),
        },
    }


@router.get("/hosted/usage")
async def get_own_usage(
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Own hosted usage only, keyed by the signed-in caller."""
    return await asyncio.to_thread(
        hosted_caps.usage_for_user, db, str(current_user["id"])
    )


@router.get("/admin/hosted-caps")
async def get_hosted_caps(
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    return await asyncio.to_thread(_admin_view, db)


@router.patch("/admin/hosted-caps")
async def patch_hosted_caps(
    body: HostedCapsPatch,
    request: Request,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    patch = body.model_dump(exclude_none=True)
    if not patch:
        raise HTTPException(status_code=400, detail="nothing to update")
    try:
        cleaned = hosted_caps.validate_caps_patch(patch)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    caps = await asyncio.to_thread(hosted_caps.update_caps, db, patch)
    # Audit the change, field names and cap values only. No secret
    # exists in this payload by construction.
    _audit(
        db,
        "hosted_caps_updated",
        str(current_user.get("email") or current_user.get("id")),
        {"changes": cleaned},
    )
    return await asyncio.to_thread(_admin_view, db)
