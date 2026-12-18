"""Approval queue for connector write actions invoked over GraphQL.

A write action changes things outside AgentOS. Over REST an admin
runs one directly and a member runs one through an agent run that
parks for approval. An API key calling GraphQL is neither: it must
never approve its own write. So a GraphQL write creates a pending
request here binding the exact connection, action and params, and
nothing runs until a workspace member approves it in the UI (or the
REST twin). Four-eyes applies: the requester cannot decide when
another eligible approver exists, solo fallback is audited, and a
request expires after 24 hours instead of waiting forever.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone

from app.core.collections import CONNECTOR_APPROVALS
from app.core.db import AnyDB, now_iso, stamp
from app.services import approval_service, audit_service, connector_service
from app.services.connectors.sdk import ConnectorError

EXPIRY_HOURS = 24


class ConnectorApprovalError(ConnectorError):
    pass


def _params_hash(params: dict) -> str:
    return hashlib.sha256(
        json.dumps(params or {}, sort_keys=True, default=str).encode()
    ).hexdigest()


def _connection_fingerprint(connection: dict | None, action_name: str,
                            action_write: bool) -> str:
    """Bind an approval to the connection it was requested against.

    Credential rotation, disconnect, or the action turning from a
    write into a read (or back) all change this. Health-check fields
    do not: a test ping is not drift.
    """
    connection = connection or {}
    blob = connection.get("encrypted_credentials") or ""
    return hashlib.sha256(json.dumps({
        "connection_id": str(connection.get("id") or ""),
        "connector_id": connection.get("connector_id"),
        "status": connection.get("status"),
        "deleted": bool(connection.get("deleted_at")),
        "credentials_hash": hashlib.sha256(str(blob).encode()).hexdigest(),
        "action_name": action_name,
        "action_write": bool(action_write),
    }, sort_keys=True, default=str).encode()).hexdigest()


def _public(row: dict) -> dict:
    return {
        "id": str(row.get("id")),
        "workspace_id": str(row.get("workspace_id")),
        "connection_id": row.get("connection_id"),
        "connector_id": row.get("connector_id"),
        "action_name": row.get("action_name"),
        "params": row.get("params") or {},
        "params_hash": row.get("params_hash"),
        "state_fingerprint": row.get("state_fingerprint"),
        "status": row.get("status"),
        "requested_by": row.get("requested_by"),
        "decided_by": row.get("decided_by"),
        "created_at": row.get("created_at"),
        "expires_at": row.get("expires_at"),
        "decided_at": row.get("decided_at"),
        "result": row.get("result"),
    }


def request_write(
    db: AnyDB,
    workspace_id: str,
    connection_id: str,
    action_name: str,
    params: dict | None,
    *,
    user_id: str | None,
) -> dict:
    """Create a pending approval. Validates the action is a write and
    the params are well-formed now, so an approver never approves a
    request that was doomed from the start."""
    if not connector_service.action_is_write(
        db, workspace_id, connection_id, action_name
    ):
        raise ConnectorApprovalError(
            "That action is a read; run it directly instead of "
            "requesting approval.",
            status_code=400,
        )
    connection = connector_service.get_connection(db, workspace_id, connection_id)
    clean = dict(params or {})
    # Validate params against the action schema without running it.
    from app.services.connectors import REGISTRY
    from app.services.connectors.sdk import validate_params

    connector = REGISTRY.get(str((connection or {}).get("connector_id") or ""))
    action = connector.action(action_name) if connector else None
    if action is None:
        raise ConnectorApprovalError("Action not found", status_code=404)
    clean = validate_params(action, clean)
    expires = datetime.now(timezone.utc) + timedelta(hours=EXPIRY_HOURS)
    row = stamp(
        {
            "workspace_id": str(workspace_id),
            "connection_id": str(connection_id),
            "connector_id": (connection or {}).get("connector_id"),
            "action_name": action_name,
            "params": clean,
            "params_hash": _params_hash(clean),
            "state_fingerprint": _connection_fingerprint(
                connection, action_name, True
            ),
            "status": "pending",
            "requested_by": str(user_id) if user_id else None,
            "decided_by": None,
            "expires_at": expires.isoformat().replace("+00:00", "Z"),
            "decided_at": None,
            "result": None,
        }
    )
    db.add(CONNECTOR_APPROVALS, row)
    audit_service.record_security_event(
        db, "approval.connector_write_requested",
        user_id=str(user_id) if user_id else None,
        workspace_id=str(workspace_id),
        resource_type="connector_action",
        resource_id=f"{connection_id}:{action_name}",
        details={"approval_id": str(row["id"]), "params_hash": row["params_hash"]},
    )
    return _public(row)


def list_approvals(db: AnyDB, workspace_id: str, *, status: str | None = None) -> list[dict]:
    rows = [
        r
        for r in db.query(CONNECTOR_APPROVALS, "workspace_id", str(workspace_id))
        if not r.get("deleted_at")
    ]
    for row in rows:
        _expire_if_needed(db, row)
    if status:
        rows = [r for r in rows if r.get("status") == status]
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return [_public(r) for r in rows[:100]]


def get_approval(db: AnyDB, workspace_id: str, approval_id: str) -> dict | None:
    row = db.get(CONNECTOR_APPROVALS, str(approval_id))
    if row is None or row.get("deleted_at"):
        return None
    if str(row.get("workspace_id") or "") != str(workspace_id):
        return None
    _expire_if_needed(db, row)
    return _public(row)


def _expire_if_needed(db: AnyDB, row: dict) -> None:
    if row.get("status") != "pending":
        return
    if (row.get("expires_at") or "") < now_iso():
        row["status"] = "expired"
        row["decided_at"] = now_iso()
        db.set(CONNECTOR_APPROVALS, str(row["id"]), row)


async def decide(
    db: AnyDB,
    workspace_id: str,
    approval_id: str,
    *,
    approve: bool,
    user_id: str | None,
) -> dict:
    """Approve (runs the exact bound params once) or reject."""
    row = db.get(CONNECTOR_APPROVALS, str(approval_id))
    if row is None or row.get("deleted_at") or str(
        row.get("workspace_id") or ""
    ) != str(workspace_id):
        raise ConnectorApprovalError("Approval not found", status_code=404)
    _expire_if_needed(db, row)
    if row.get("status") != "pending":
        raise ConnectorApprovalError(
            f"This request is already {row.get('status')}.", status_code=409
        )
    allowed, solo, reason = approval_service.check_decider(
        db, workspace_id, row.get("requested_by"), user_id
    )
    if not allowed:
        audit_service.record_security_event(
            db, "approval.self_approve_blocked",
            user_id=str(user_id) if user_id else None,
            workspace_id=str(workspace_id),
            resource_type="connector_action",
            resource_id=f"{row.get('connection_id')}:{row.get('action_name')}",
            details={"approval_id": str(row["id"]), "surface": "connector_graphql"},
        )
        raise ConnectorApprovalError(reason, status_code=403)
    if _params_hash(row.get("params") or {}) != row.get("params_hash"):
        raise ConnectorApprovalError(
            "The stored params no longer match the approved hash; "
            "refusing to run. Request it again.",
            status_code=409,
        )
    if approve and row.get("state_fingerprint"):
        connection = connector_service.get_connection(
            db, workspace_id, str(row.get("connection_id"))
        )
        try:
            still_write = connector_service.action_is_write(
                db, workspace_id, str(row.get("connection_id")),
                str(row.get("action_name")),
            )
        except Exception:
            still_write = False
        current = _connection_fingerprint(
            connection, str(row.get("action_name")), still_write
        )
        if current != row.get("state_fingerprint"):
            row["status"] = "stale"
            row["decided_by"] = str(user_id) if user_id else None
            row["decided_at"] = now_iso()
            db.set(CONNECTOR_APPROVALS, str(row["id"]), row)
            audit_service.record_security_event(
                db, "approval.connector_write_stale_blocked",
                user_id=str(user_id) if user_id else None,
                workspace_id=str(workspace_id),
                resource_type="connector_action",
                resource_id=f"{row.get('connection_id')}:{row.get('action_name')}",
                details={"approval_id": str(row["id"])},
            )
            raise ConnectorApprovalError(
                "The connection changed while this approval was parked "
                "(credentials rotated, disconnected, or the action is "
                "no longer the same write). Nothing ran. Request it "
                "again against current state.",
                status_code=409,
            )
    if not approval_service.claim_decision(
        db, f"connector:{row['id']}", str(row["id"]),
        "approve" if approve else "reject",
    ):
        raise ConnectorApprovalError(
            "This request was already decided.", status_code=409
        )
    row["decided_by"] = str(user_id) if user_id else None
    row["decided_at"] = now_iso()
    if not approve:
        row["status"] = "rejected"
        db.set(CONNECTOR_APPROVALS, str(row["id"]), row)
        audit_service.record_security_event(
            db, "approval.connector_write_rejected",
            user_id=str(user_id) if user_id else None,
            workspace_id=str(workspace_id),
            resource_type="connector_action",
            resource_id=f"{row.get('connection_id')}:{row.get('action_name')}",
            details={"approval_id": str(row["id"]), "solo_fallback": solo},
        )
        return _public(row)
    # Mark decided before running so a crash mid-run cannot leave a
    # pending row someone approves a second time.
    row["status"] = "approved"
    db.set(CONNECTOR_APPROVALS, str(row["id"]), row)
    try:
        result = await connector_service.run_action(
            db,
            str(workspace_id),
            str(row.get("connection_id")),
            str(row.get("action_name")),
            dict(row.get("params") or {}),
        )
    except ConnectorError as exc:
        result = {"ok": False, "detail": exc.message,
                  "result": {"error": exc.message}}
    row["result"] = result
    row["status"] = "completed" if result.get("ok") else "failed"
    db.set(CONNECTOR_APPROVALS, str(row["id"]), row)
    audit_service.record_security_event(
        db, "approval.connector_write_run",
        user_id=str(user_id) if user_id else None,
        workspace_id=str(workspace_id),
        resource_type="connector_action",
        resource_id=f"{row.get('connection_id')}:{row.get('action_name')}",
        details={
            "approval_id": str(row["id"]),
            "ok": bool(result.get("ok")),
            "solo_fallback": solo,
        },
    )
    return _public(row)
