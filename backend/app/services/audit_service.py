"""Security audit events: one writer for every sensitive action.

Login, API keys, role and member changes, invites, export, delete,
approval decisions and backup/restore all land in ``audit_logs``
through here, so the Telemetry audit view shows the whole story
instead of only tool calls. Best-effort by design: an audit failure
is logged, never raised into the action it describes. Secret-looking
detail values are redacted before storage, the audit log must never
become a credential dump.
"""

import logging

from app.core.collections import AUDIT
from app.core.db import AnyDB, stamp

logger = logging.getLogger(__name__)

_SECRET_HINTS = (
    "password", "secret", "token", "api_key", "apikey", "full_key", "authorization",
    "cookie", "credential", "private_key", "otp",
)


def _redact(value):
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            lowered = str(key).lower()
            if any(hint in lowered for hint in _SECRET_HINTS):
                out[key] = "[redacted]"
            else:
                out[key] = _redact(item)
        return out
    if isinstance(value, (list, tuple)):
        return [_redact(item) for item in value]
    if isinstance(value, str) and len(value) > 500:
        return value[:500] + "... [truncated]"
    return value


def record_security_event(
    db: AnyDB,
    action: str,
    *,
    user_id: str | None = None,
    workspace_id: str | None = None,
    resource_type: str = "account",
    resource_id: str | None = None,
    details: dict | None = None,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> dict | None:
    """Write one audit row. Returns the row, or None when the write failed."""
    try:
        row = stamp({
            "workspace_id": str(workspace_id) if workspace_id else None,
            "user_id": str(user_id) if user_id else None,
            "action": str(action),
            "resource_type": resource_type,
            "resource_id": str(resource_id) if resource_id else None,
            "details": _redact(details or {}),
            "ip_address": ip_address,
            "user_agent": (user_agent or "")[:300] or None,
        })
        db.add(AUDIT, row)
        # Copy into the log pipeline. The audit row above is the truth
        # and is never sampled or dropped; the copy is best-effort.
        try:
            from app.services import log_service

            log_service.emit(
                db,
                f"audit.{action}",
                severity="info",
                component="audit",
                message=f"Audit: {action}",
                workspace_id=row.get("workspace_id"),
                user_id=row.get("user_id"),
                plane="audit",
                attributes={
                    "action": str(action),
                    "resource_type": resource_type,
                    "resource_id": row.get("resource_id"),
                    "details": row.get("details"),
                },
            )
        except Exception:  # noqa: BLE001
            pass
        return row
    except Exception as exc:  # noqa: BLE001 - audit must never fail the action
        logger.warning("audit log write failed for %s: %s", action, exc)
        return None
