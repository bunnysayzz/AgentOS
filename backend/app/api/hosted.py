"""Hosted free tier API (phases 1-4), demo/hosted mode only.

Every route here answers 404 outside demo/hosted deployment mode:
on personal (shared), local and server self-host installs the
hosted tier does not exist. Inside hosted mode:

- ``GET /hosted/usage`` (signed-in): own free-credit usage, caps
  and per-tool daily usage. No user parameter.
- ``GET /hosted/tool-samples`` (signed-in): Try sample input for
  every seeded tool class.
- ``POST /hosted/waitlist`` (public, waitlist switch on): join.
- ``GET /admin/hosted-caps`` / ``PATCH`` (superuser): switches and
  caps. Turning signup or credits on is refused until readiness
  passes (persistent storage, email sender, Turnstile).
- ``GET /admin/hosted-metrics`` (superuser): signups, waitlist,
  credits, tool volume, readiness.
- ``GET /admin/hosted-waitlist`` (superuser): waitlist emails.
- ``POST /admin/hosted-users/{id}/suspend`` and ``/unsuspend``
  (superuser): abuse action, audit-logged.

Workspace admins are not operators: ``require_superuser`` is the
only gate for admin routes.
"""

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.admin import _audit
from app.api.deps import get_current_active_user, require_superuser
from app.core import deployment
from app.core.database import get_db
from app.core.db import AnyDB
from app.core.rate_limit import check_scoped_limit, client_ip
from app.core.rows import UserRow
from app.services import hosted_caps, hosted_service

router = APIRouter(tags=["Hosted"])


def require_hosted_mode(db: AnyDB = Depends(get_db)) -> None:
    """404 outside demo/hosted mode: the tier does not exist there."""
    if not deployment.is_hosted_mode(db):
        raise HTTPException(status_code=404, detail="Not found")


class HostedCapsPatch(BaseModel):
    switches: dict | None = None
    global_caps: dict | None = None
    plan_caps: dict | None = None
    user_overrides: dict | None = None


class WaitlistJoin(BaseModel):
    email: str = Field(..., min_length=3, max_length=254)


class SuspendBody(BaseModel):
    reason: str = Field(default="", max_length=300)


# Try samples for every seeded tool class. The Tools page execute
# endpoint runs these as-is; write tools sample the caller's own
# address or a preview, never a stranger.
TOOL_SAMPLES = {
    "web-search": {"query": "AgentOS open source agents", "max_results": 3},
    "web-extract": {"url": "https://example.com", "max_chars": 2000},
    "calculator": {"expression": "(12 + 8) * 3"},
    "current-datetime": {"timezone": "Asia/Kolkata"},
    "uuid-generator": {"count": 1},
    "json-formatter": {"text": "{\"a\": 1}", "indent": 2},
    "word-counter": {"text": "hello hosted free tier"},
    "github-search": {"query": "agentos", "kind": "repositories", "max_results": 3},
    "write-code": {
        "filename": "hello.py",
        "content": "print('hello from AgentOS')\n",
        "language": "python",
    },
    "send-email": {
        "to": "your own verified email",
        "subject": "Hello from AgentOS",
        "message": "This is my first hosted send-email test.",
    },
    "search-knowledge-base": {"query": "refund policy"},
    "get-order-status": {"order_id": "ORD-1234"},
    "slack-notify": {"message": "Hello from AgentOS (preview)", "channel": "general"},
    "starter-weather": {"latitude": 28.61, "longitude": 77.2},
    "starter-currency": {"base": "USD", "symbols": "INR"},
    "starter-qr": {"data": "https://example.com"},
    "starter-orders-summary": {
        "orders": [
            {"city": "Delhi", "amount": 120},
            {"city": "Delhi", "amount": 80},
            {"city": "Pune", "amount": 50},
        ]
    },
    "http-example": {},
}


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
        "readiness": hosted_service.readiness(db),
    }


@router.get("/hosted/usage", dependencies=[Depends(require_hosted_mode)])
async def get_own_usage(
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Own hosted usage only, keyed by the signed-in caller."""
    usage = await asyncio.to_thread(
        hosted_caps.usage_for_user, db, str(current_user["id"])
    )
    usage["tool_usage_today"] = await asyncio.to_thread(
        hosted_service.tool_usage_today, db, str(current_user["id"])
    )
    usage["verified"] = bool(current_user.get("is_verified"))
    return usage


@router.get("/hosted/tool-samples", dependencies=[Depends(require_hosted_mode)])
async def get_tool_samples(
    current_user: UserRow = Depends(get_current_active_user),
):
    return {"samples": TOOL_SAMPLES}


@router.post("/hosted/waitlist", dependencies=[Depends(require_hosted_mode)])
async def join_waitlist(
    body: WaitlistJoin, request: Request, db: AnyDB = Depends(get_db)
):
    caps = hosted_caps.get_caps(db)
    if not caps["switches"].get("waitlist_enabled"):
        raise HTTPException(status_code=404, detail="Not found")
    if not check_scoped_limit(f"hosted-waitlist:{client_ip(request)}", 5, 3600):
        raise HTTPException(status_code=429, detail="Too many waitlist joins. Try again later.")
    try:
        return await asyncio.to_thread(
            hosted_service.join_waitlist, db, body.email, client_ip(request)
        )
    except hosted_service.HostedError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


@router.get("/admin/hosted-caps", dependencies=[Depends(require_hosted_mode)])
async def get_hosted_caps(
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    return await asyncio.to_thread(_admin_view, db)


@router.patch("/admin/hosted-caps", dependencies=[Depends(require_hosted_mode)])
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
        hosted_service.check_switches_may_turn_on(db, cleaned)
    except hosted_service.HostedError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    caps = await asyncio.to_thread(hosted_caps.update_caps, db, patch)
    _audit(
        db,
        "hosted_caps_updated",
        str(current_user.get("email") or current_user.get("id")),
        {"changes": cleaned},
    )
    return await asyncio.to_thread(_admin_view, db)


@router.get("/admin/hosted-metrics", dependencies=[Depends(require_hosted_mode)])
async def get_hosted_metrics(
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    return await asyncio.to_thread(hosted_service.metrics, db)


@router.get("/admin/hosted-waitlist", dependencies=[Depends(require_hosted_mode)])
async def get_hosted_waitlist(
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    rows = await asyncio.to_thread(hosted_service.list_waitlist, db)
    return {"waitlist": rows, "count": len(rows)}


@router.post(
    "/admin/hosted-users/{user_id}/suspend",
    dependencies=[Depends(require_hosted_mode)],
)
async def suspend_user(
    user_id: str,
    body: SuspendBody,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    try:
        result = await asyncio.to_thread(
            hosted_service.set_suspended, db, user_id, True, body.reason
        )
    except hosted_service.HostedError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    _audit(
        db,
        "hosted_user_suspended",
        str(current_user.get("email") or current_user.get("id")),
        {"user_id": user_id, "reason": body.reason[:300]},
    )
    return result


@router.post(
    "/admin/hosted-users/{user_id}/unsuspend",
    dependencies=[Depends(require_hosted_mode)],
)
async def unsuspend_user(
    user_id: str,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    try:
        result = await asyncio.to_thread(
            hosted_service.set_suspended, db, user_id, False
        )
    except hosted_service.HostedError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    _audit(
        db,
        "hosted_user_unsuspended",
        str(current_user.get("email") or current_user.get("id")),
        {"user_id": user_id},
    )
    return result
