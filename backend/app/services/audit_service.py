"""Security audit events: one writer for every sensitive action.

Login, API keys, role and member changes, invites, export, delete,
approval decisions and backup/restore all land in ``audit_logs``
through here, so the Telemetry audit view shows the whole story
instead of only tool calls. Best-effort by design: an audit failure
is logged, never raised into the action it describes. Secret-looking
detail values are redacted before storage, the audit log must never
become a credential dump.
"""

import hashlib
import json
import logging

from app.core.collections import AUDIT, SYSTEM_STATE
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
        # Hash chain (batch 12): each row commits to the previous
        # row's hash, so editing or deleting history breaks verify.
        # The head lives in system_state; export carries the chain
        # for offline verification. Best-effort like the row itself:
        # a chain failure never blocks the action being audited.
        try:
            head = db.get(SYSTEM_STATE, "audit_chain_head") or {}
            row["prev_hash"] = head.get("hash") or "genesis"
            row["hash"] = audit_row_hash(row)
        except Exception:  # noqa: BLE001
            row["prev_hash"] = None
            row["hash"] = None
        db.add(AUDIT, row)
        if row.get("hash"):
            try:
                db.set(SYSTEM_STATE, "audit_chain_head", {
                    "id": "audit_chain_head",
                    "hash": row["hash"],
                    "row_id": str(row.get("id")),
                    "created_at": row.get("created_at"),
                })
            except Exception:  # noqa: BLE001
                pass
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


def audit_row_hash(row: dict) -> str:
    """Hash over the row's committed fields plus prev_hash."""
    committed = {
        key: row.get(key)
        for key in (
            "id", "created_at", "workspace_id", "user_id", "action",
            "resource_type", "resource_id", "details", "prev_hash",
        )
    }
    raw = json.dumps(committed, sort_keys=True, separators=(",", ":"),
                     default=str).encode()
    return hashlib.sha256(raw).hexdigest()


def export_audit_chain(db: AnyDB, workspace_id: str | None = None,
                       limit: int = 1000) -> dict:
    """Hash-chained audit export. Rows without a hash (written before
    the chain existed) are named as unchained, never silently
    presented as verified."""
    rows = db.query(AUDIT)
    if workspace_id:
        rows = [r for r in rows
                if str(r.get("workspace_id") or "") == str(workspace_id)]
    rows.sort(key=lambda r: (r.get("created_at") or "", str(r.get("id"))))
    rows = rows[-max(1, min(limit, 5000)):]
    exported = [
        {key: r.get(key) for key in (
            "id", "created_at", "workspace_id", "user_id", "action",
            "resource_type", "resource_id", "details",
            "prev_hash", "hash",
        )}
        for r in rows
    ]
    return {
        "format": "agentos-audit-chain",
        "version": 1,
        "workspace_id": workspace_id,
        "rows": exported,
        "verification": verify_audit_chain(exported),
    }


def verify_audit_chain(rows: list[dict]) -> dict:
    """Verify hashes and linkage. A gap is reported, not hidden:
    exports sliced by workspace or limit start mid-chain, so the
    first row's prev_hash is an anchor, not genesis."""
    chained = 0
    unchained = 0
    broken: list[str] = []
    prev_hash = None
    for row in rows:
        if not row.get("hash"):
            unchained += 1
            continue
        chained += 1
        if audit_row_hash(row) != row["hash"]:
            broken.append(str(row.get("id")))
        if prev_hash is not None and row.get("prev_hash") != prev_hash:
            # Linkage gap: a row between these two is missing from
            # this export (filtered or deleted). Named, not hidden.
            broken.append(f"gap-before:{row.get('id')}")
        prev_hash = row["hash"]
    return {
        "ok": not broken,
        "chained_rows": chained,
        "unchained_rows": unchained,
        "broken": broken,
        "head_hash": prev_hash,
    }
