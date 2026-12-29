"""Webhook debugger service - test, inspect, and retry webhook calls."""

import json
import time

import httpx

from app.core.collections import WEBHOOK_LOGS
from app.core.db import AnyDB, new_id, now_iso
from app.services.ssrf_guard import SSRFBlockedError, check_url_allowed, pinned_target


def log_webhook(
    db: AnyDB,
    workspace_id: str,
    webhook_id: str,
    direction: str,  # "inbound" or "outbound"
    method: str,
    url: str,
    headers: dict | None = None,
    body: str | None = None,
    status_code: int | None = None,
    response_body: str | None = None,
    duration_ms: int | None = None,
    error: str | None = None,
    dedupe_key: str | None = None,
) -> dict:
    """Log a webhook request/response for debugging.

    The stored URL is origin + first path segment only: webhook
    URLs carry tokens in path and query (Slack, Discord, signed
    callbacks), and a debug log must not become a token store.
    Credential headers are dropped the same way.
    """
    from urllib.parse import urlparse

    parsed = urlparse(url or "")
    first_segment = (parsed.path or "/").split("/")[1] if parsed.path else ""
    safe_url = (
        f"{parsed.scheme}://{parsed.hostname or ''}"
        + (f":{parsed.port}" if parsed.port else "")
        + (f"/{first_segment}/..." if first_segment else "/")
    ) if parsed.scheme and parsed.hostname else "[redacted url]"
    entry = {
        "id": new_id(),
        "workspace_id": workspace_id,
        "webhook_id": webhook_id,
        "direction": direction,
        "method": method,
        "url": safe_url,
        "headers": {
            k: v for k, v in (headers or {}).items()
            if not any(
                part in k.lower()
                for part in ("authorization", "cookie", "api-key", "apikey", "token", "secret")
            )
        },
        "body": body,
        "status_code": status_code,
        "response_body": response_body[:4000] if response_body else None,
        "duration_ms": duration_ms,
        "error": error,
        # Inbound deliveries carry this so a replayed delivery (same
        # token plus payload hash) can be answered from the first
        # record instead of running the target again.
        "dedupe_key": dedupe_key,
        "created_at": now_iso(),
    }
    db.add(WEBHOOK_LOGS, entry)
    return entry


def list_webhook_logs(
    db: AnyDB,
    workspace_id: str,
    webhook_id: str | None = None,
    limit: int = 50,
) -> list[dict]:
    """List recent webhook logs for a workspace."""
    if webhook_id:
        rows = db.query(WEBHOOK_LOGS, "webhook_id", webhook_id)
    else:
        rows = db.query(WEBHOOK_LOGS, "workspace_id", workspace_id)
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return rows[:limit]


def get_webhook_log(db: AnyDB, log_id: str) -> dict | None:
    """Get a specific webhook log entry."""
    return db.get(WEBHOOK_LOGS, log_id)


def _is_safe_url(url: str) -> bool:
    """SSRF protection via the shared guard: DNS is resolved and
    every answer checked, so a public name pointing at a private
    address is blocked, not just literal private IPs."""
    try:
        check_url_allowed(url)
        return True
    except SSRFBlockedError:
        return False


def test_webhook(
    db: AnyDB,
    workspace_id: str,
    url: str,
    method: str = "POST",
    headers: dict | None = None,
    body: str | None = None,
) -> dict:
    """Send a test webhook and log the result."""
    start = time.monotonic()
    error = None
    status_code = None
    response_body = None
    
    if not _is_safe_url(url):
        return {
            "id": new_id(),
            "workspace_id": workspace_id,
            "webhook_id": "test",
            "direction": "outbound",
            "method": method,
            "url": url,
            "headers": {},
            "body": body,
            "status_code": None,
            "response_body": None,
            "duration_ms": 0,
            "error": "Blocked: URL points to a private/internal network (SSRF protection)",
            "created_at": now_iso(),
        }
    
    try:
        # Send-time pin: connect to the exact IP the guard checked,
        # never re-resolve. Redirects are not followed, a 3xx comes
        # back as the result instead of bouncing to a new target.
        target = pinned_target(url)
        with httpx.Client(timeout=10.0, follow_redirects=False, trust_env=False) as client:
            req_headers = {**(headers or {}), **target.headers}
            send_url = target.url
            extensions = target.extensions or None
            req_body = None
            if body:
                try:
                    req_body = json.loads(body)
                except json.JSONDecodeError:
                    req_body = body
            
            if method.upper() == "GET":
                resp = client.get(send_url, headers=req_headers, extensions=extensions)
            elif method.upper() == "PUT":
                resp = client.put(send_url, headers=req_headers, json=req_body if isinstance(req_body, dict) else None, extensions=extensions)
            elif method.upper() == "PATCH":
                resp = client.patch(send_url, headers=req_headers, json=req_body if isinstance(req_body, dict) else None, extensions=extensions)
            elif method.upper() == "DELETE":
                resp = client.delete(send_url, headers=req_headers, extensions=extensions)
            else:
                resp = client.post(send_url, headers=req_headers, json=req_body if isinstance(req_body, dict) else None, extensions=extensions)
            
            status_code = resp.status_code
            response_body = resp.text[:4000]
    except Exception as e:
        error = str(e)
    
    duration_ms = int((time.monotonic() - start) * 1000)
    
    # Log the test
    entry = log_webhook(
        db, workspace_id, "test",
        direction="outbound",
        method=method,
        url=url,
        headers=headers,
        body=body,
        status_code=status_code,
        response_body=response_body,
        duration_ms=duration_ms,
        error=error,
    )
    
    return entry


def retry_webhook(db: AnyDB, log_id: str) -> dict:
    """Retry a webhook from a previous log entry."""
    original = db.get(WEBHOOK_LOGS, log_id)
    if not original:
        from app.services.workspace_service import WorkspaceNotFoundError
        raise WorkspaceNotFoundError()
    
    # Re-send with original parameters
    return test_webhook(
        db,
        workspace_id=original["workspace_id"],
        url=original["url"],
        method=original["method"],
        headers=original.get("headers"),
        body=original.get("body"),
    )
