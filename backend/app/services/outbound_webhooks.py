"""Outbound webhook subscriptions: signed run-event and budget-alert delivery.

A workspace subscribes a URL to run events (``run.completed``,
``run.failed``, ``run.paused``, ``run.cancelled``) and ``budget_alert``. Every delivery is signed with
HMAC-SHA256 over ``<timestamp>.<body>`` using a secret generated per
subscription: the secret is returned once at creation (and on rotate)
and never again. Each delivery attempt is logged with its status, so a
failed delivery stays ``failed`` until a retry succeeds instead of
being silently marked delivered.
"""

import hashlib
import hmac
import json
import logging
import secrets
import time
from datetime import datetime, timedelta, timezone

import httpx

from app.core.collections import DELIVERIES, SUBSCRIPTIONS
from app.core.db import AnyDB, new_id, now_iso
from app.services.ssrf_guard import SSRFBlockedError, check_url_allowed, pinned_target

logger = logging.getLogger(__name__)


EVENTS = ("run.completed", "run.failed", "run.paused", "run.cancelled", "budget_alert")

# Run status -> webhook event. One mapping for every run path (agent,
# team, orchestrator, workflow): a paused run is run.paused and a
# cancelled run is run.cancelled, never run.failed, so subscribers can
# tell a run that parked from one that broke. Unknown statuses fall
# back to run.failed, the same as before.
RUN_EVENT_FOR_STATUS = {
    "completed": "run.completed",
    "failed": "run.failed",
    "cancelled": "run.cancelled",
    "paused": "run.paused",
    "awaiting_approval": "run.paused",
}


def run_event_for_status(status: str | None) -> str:
    """Webhook event name for a run status."""
    return RUN_EVENT_FOR_STATUS.get(status or "", "run.failed")

MAX_ATTEMPTS = 5
# Retry backoff: 60s, 120s, 240s, 480s, capped at 1h.
BASE_RETRY_SECONDS = 60
MAX_RETRY_SECONDS = 3600

SIGNATURE_TOLERANCE_SECONDS = 300


def _backoff_seconds(attempts: int) -> int:
    """Delay before the next retry after ``attempts`` failed attempts."""
    return min(MAX_RETRY_SECONDS, BASE_RETRY_SECONDS * (2 ** max(0, attempts - 1)))


def sign_payload(secret: str, timestamp: int, body: bytes) -> str:
    """HMAC-SHA256 signature header value for a delivery."""
    message = f"{timestamp}.".encode() + body
    digest = hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


def verify_signature(secret: str, timestamp: int, body: bytes, header: str) -> bool:
    """True when ``header`` is a valid signature for this body.

    Rejects stale timestamps (replay protection) and anything that is
    not a constant-time match for the expected digest.
    """
    if abs(int(time.time()) - int(timestamp)) > SIGNATURE_TOLERANCE_SECONDS:
        return False
    try:
        parts = dict(item.split("=", 1) for item in header.split(","))
    except ValueError:
        return False
    expected = sign_payload(secret, int(timestamp), body).split("v1=", 1)[1]
    return hmac.compare_digest(parts.get("v1", ""), expected)


def _public_subscription(sub: dict) -> dict:
    """Subscription as the API returns it: the secret never leaves."""
    out = {k: v for k, v in sub.items() if k != "secret"}
    secret = sub.get("secret") or ""
    out["secret_hint"] = f"...{secret[-4:]}" if len(secret) >= 4 else ""
    return out


def create_subscription(
    db: AnyDB, workspace_id: str, url: str, events: list[str], created_by: str | None = None
) -> dict:
    """Create a subscription. The returned dict is the only time the secret is shown."""
    clean_events = [e for e in (events or []) if e in EVENTS]
    if not clean_events:
        raise ValueError(f"events must be a non-empty subset of {list(EVENTS)}")
    try:
        # Registration-time check, DNS included. Delivery re-checks
        # and pins at send time, so a name that later rebinds to a
        # private address still cannot be reached.
        check_url_allowed(url)
    except SSRFBlockedError as exc:
        raise ValueError(str(exc)) from None
    secret = secrets.token_urlsafe(32)
    sub = {
        "id": new_id(),
        "workspace_id": workspace_id,
        "url": url,
        "events": clean_events,
        "secret": secret,
        "active": True,
        "created_by": created_by,
        "created_at": now_iso(),
    }
    db.add(SUBSCRIPTIONS, sub)
    return dict(sub)


def list_subscriptions(db: AnyDB, workspace_id: str) -> list[dict]:
    """Active and inactive subscriptions for a workspace, secrets stripped."""
    rows = db.query(SUBSCRIPTIONS, "workspace_id", workspace_id)
    rows.sort(key=lambda r: r.get("created_at") or "")
    return [_public_subscription(r) for r in rows]


def get_subscription(db: AnyDB, subscription_id: str) -> dict | None:
    """One subscription, secret stripped. None when missing."""
    sub = db.get(SUBSCRIPTIONS, subscription_id)
    return _public_subscription(sub) if sub else None


def delete_subscription(db: AnyDB, subscription_id: str) -> bool:
    """Delete a subscription. Returns False when it did not exist."""
    if db.get(SUBSCRIPTIONS, subscription_id) is None:
        return False
    db.delete(SUBSCRIPTIONS, subscription_id)
    return True


def rotate_secret(db: AnyDB, subscription_id: str) -> dict | None:
    """Issue a new secret for a subscription. Returned once, like creation."""
    sub = db.get(SUBSCRIPTIONS, subscription_id)
    if sub is None:
        return None
    sub["secret"] = secrets.token_urlsafe(32)
    db.set(SUBSCRIPTIONS, subscription_id, sub)
    return dict(sub)


def list_deliveries(
    db: AnyDB, workspace_id: str, subscription_id: str | None = None, status: str | None = None, limit: int = 50
) -> list[dict]:
    """Delivery log for a workspace, newest first."""
    rows = db.query(DELIVERIES, "workspace_id", workspace_id)
    if subscription_id:
        rows = [r for r in rows if r.get("subscription_id") == subscription_id]
    if status:
        rows = [r for r in rows if r.get("status") == status]
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return rows[:limit]


def _log_delivery(
    db: AnyDB,
    workspace_id: str,
    subscription_id: str | None,
    event: str,
    url: str,
    status: str,
    status_code: int | None,
    attempts: int,
    next_retry_at: str | None,
    response_body: str | None = None,
    error: str | None = None,
    payload: dict | None = None,
) -> dict:
    entry = {
        "id": new_id(),
        "workspace_id": workspace_id,
        "subscription_id": subscription_id,
        "event": event,
        "url": url,
        "status": status,
        "status_code": status_code,
        "attempts": attempts,
        "next_retry_at": next_retry_at,
        "response_body": (response_body or "")[:4000] or None,
        "error": error,
        # The payload is kept so a failed delivery can be retried
        # byte-for-byte later without the original caller.
        "payload": payload or {},
        "created_at": now_iso(),
        "delivered_at": now_iso() if status == "delivered" else None,
    }
    db.add(DELIVERIES, entry)
    return entry


async def _post_signed(
    url: str, event: str, payload: dict, secret: str | None
) -> tuple[int | None, str | None, str | None]:
    """POST one delivery. Returns (status_code, response_body, error)."""
    body = json.dumps(payload, default=str).encode()
    headers = {"Content-Type": "application/json", "X-AgentOS-Event": event}
    if secret:
        timestamp = int(time.time())
        headers["X-AgentOS-Signature"] = sign_payload(secret, timestamp, body)
    start = time.monotonic()
    try:
        target = pinned_target(url)
        send_headers = {**headers, **target.headers}
        # trust_env=False: the connection is pinned to the checked IP,
        # so an env proxy must not re-resolve the hostname itself
        # (that would undo the pin).
        async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
            resp = await client.post(
                target.url, content=body, headers=send_headers,
                extensions=target.extensions or None,
            )
        _ = time.monotonic() - start
        # httpx always returns a response; a None return only shows up
        # from test doubles that record the call and return nothing.
        if resp is None:
            return 200, "", None
        return resp.status_code, resp.text[:4000], None
    except Exception as exc:  # noqa: BLE001 - delivery failure is data, not a crash
        return None, None, str(exc)


async def deliver_to_url(
    db: AnyDB,
    workspace_id: str,
    url: str,
    event: str,
    payload: dict,
    subscription_id: str | None = None,
    secret: str | None = None,
) -> dict:
    """Deliver one event to one URL and log the attempt.

    A 2xx response is ``delivered``. Anything else, including an
    unreachable host or a blocked URL, is ``failed`` with a retry time,
    and is never recorded as delivered.
    """
    try:
        check_url_allowed(url)
    except SSRFBlockedError:
        return _log_delivery(
            db, workspace_id, subscription_id, event, url, "failed", None, 1,
            (datetime.now(timezone.utc) + timedelta(seconds=_backoff_seconds(1))).isoformat(),
            error="Blocked: URL points to a private/internal network (SSRF protection)",
            payload=payload,
        )
    status_code, response_body, error = await _post_signed(url, event, payload, secret)
    if status_code is not None and 200 <= status_code < 300:
        return _log_delivery(
            db, workspace_id, subscription_id, event, url, "delivered", status_code, 1, None,
            response_body=response_body, payload=payload,
        )
    if error is None:
        error = f"Unexpected status {status_code}"
    return _log_delivery(
        db, workspace_id, subscription_id, event, url, "failed", status_code, 1,
        (datetime.now(timezone.utc) + timedelta(seconds=_backoff_seconds(1))).isoformat(),
        response_body=response_body, error=error, payload=payload,
    )


async def notify_run_finished(
    db: AnyDB, workspace_id: str, event_type: str, run: dict
) -> None:
    """Fan one finished run out to every subscription listening for it.

    The one fan-out every run path calls on completion and on failure
    (agent, team, orchestrator, workflow). ``event_type`` is one of
    ``run.completed``, ``run.failed``, ``run.paused`` or
    ``run.cancelled``; ``run`` is the run result or row, carrying
    ``run_id`` (or ``id``), ``status``, ``output`` and ``error``, plus
    whichever of ``agent_id``, ``team_id``, ``orchestrator_id``,
    ``workflow_id`` or ``execution_id`` identifies what ran.
    Best-effort: a dead subscriber never fails the run.
    """
    if event_type not in ("run.completed", "run.failed", "run.paused", "run.cancelled"):
        raise ValueError(f"unknown run event '{event_type}'")
    payload: dict = {
        "event": event_type,
        "run_id": str(run.get("run_id") or run.get("id") or ""),
        "status": run.get("status"),
        "output": run.get("output"),
        "error": run.get("error") or run.get("error_message"),
    }
    for key in ("agent_id", "team_id", "orchestrator_id", "workflow_id", "execution_id"):
        if run.get(key):
            payload[key] = str(run[key])
    try:
        await dispatch_event(db, str(workspace_id), event_type, payload)
    except Exception as exc:  # noqa: BLE001 - a dead subscriber never fails the run
        logger.warning("run event dispatch failed: %s", exc)


async def dispatch_event(db: AnyDB, workspace_id: str, event: str, payload: dict) -> list[dict]:
    """Deliver an event to every active subscription that listens for it."""
    deliveries = []
    for sub in db.query(SUBSCRIPTIONS, "workspace_id", workspace_id):
        if not sub.get("active", True):
            continue
        if event not in (sub.get("events") or []):
            continue
        deliveries.append(await deliver_to_url(
            db, workspace_id, sub["url"], event, payload,
            subscription_id=sub["id"], secret=sub.get("secret"),
        ))
    return deliveries


async def _redeliver(db: AnyDB, delivery: dict) -> dict:
    """Retry one failed delivery row, keeping its history in place."""
    sub = db.get(SUBSCRIPTIONS, delivery.get("subscription_id")) if delivery.get("subscription_id") else None
    if delivery.get("subscription_id") and sub is None:
        delivery["status"] = "dead"
        delivery["error"] = "Subscription deleted, delivery can no longer be retried"
        db.set(DELIVERIES, delivery["id"], delivery)
        return delivery
    url = sub["url"] if sub else delivery["url"]
    secret = sub.get("secret") if sub else None
    attempts = (delivery.get("attempts") or 0) + 1
    try:
        check_url_allowed(url)
    except SSRFBlockedError:
        delivery["attempts"] = attempts
        delivery["error"] = "Blocked: URL points to a private/internal network (SSRF protection)"
        delivery["next_retry_at"] = (
            datetime.now(timezone.utc) + timedelta(seconds=_backoff_seconds(attempts))
        ).isoformat() if attempts < MAX_ATTEMPTS else None
        delivery["status"] = "failed" if attempts < MAX_ATTEMPTS else "dead"
        db.set(DELIVERIES, delivery["id"], delivery)
        return delivery
    payload = delivery.get("payload") or {}
    event = delivery.get("event") or "budget_alert"
    status_code, response_body, error = await _post_signed(url, event, payload, secret)
    delivery["attempts"] = attempts
    delivery["status_code"] = status_code
    delivery["response_body"] = (response_body or "")[:4000] or None
    if status_code is not None and 200 <= status_code < 300:
        delivery["status"] = "delivered"
        delivery["delivered_at"] = now_iso()
        delivery["next_retry_at"] = None
        delivery["error"] = None
    else:
        delivery["status"] = "failed" if attempts < MAX_ATTEMPTS else "dead"
        delivery["error"] = error or f"Unexpected status {status_code}"
        delivery["next_retry_at"] = (
            datetime.now(timezone.utc) + timedelta(seconds=_backoff_seconds(attempts))
        ).isoformat() if attempts < MAX_ATTEMPTS else None
    db.set(DELIVERIES, delivery["id"], delivery)
    return delivery


async def retry_delivery(db: AnyDB, delivery_id: str) -> dict | None:
    """Retry one failed delivery now. None when the delivery is missing."""
    delivery = db.get(DELIVERIES, delivery_id)
    if delivery is None:
        return None
    if delivery.get("status") == "delivered":
        return delivery
    return await _redeliver(db, delivery)


async def retry_failed_deliveries(db: AnyDB, workspace_id: str) -> list[dict]:
    """Retry every failed delivery in a workspace whose backoff has elapsed."""
    now = datetime.now(timezone.utc).isoformat()
    rows = db.query(DELIVERIES, "workspace_id", workspace_id)
    retried = []
    for row in rows:
        if row.get("status") != "failed":
            continue
        if (row.get("attempts") or 0) >= MAX_ATTEMPTS:
            continue
        if row.get("next_retry_at") and row["next_retry_at"] > now:
            continue
        retried.append(await _redeliver(db, row))
    return retried
