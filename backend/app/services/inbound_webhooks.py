"""Inbound webhook tokens: one token per trigger target.

A token is issued per target (workflow, agent, team, orchestrator) and
the target is recorded on the token row, so ``POST /api/v1/webhooks/{token}``
knows what to start without guessing from the token itself. Workflow
tokens also live on the workflow row (the legacy lookup); this table is
the one lookup the inbound endpoint trusts first, and the workflow
service keeps the two in sync.

Replay protection is a dedupe key per token plus payload hash, stored
on the inbound delivery record in ``webhook_logs``. A second delivery
with the same key inside 300 seconds is answered from the first
delivery instead of running the target again.
"""

import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone

from app.core.db import FirestoreDB, new_id, now_iso
from app.services.webhook_debugger import WEBHOOK_LOGS

TOKENS = "webhook_tokens"

TARGET_TYPES = ("workflow", "agent", "team", "orchestrator")

# A replayed delivery inside this window is answered from the first
# delivery record instead of re-running the target.
REPLAY_TOLERANCE_SECONDS = 300


def _gen_token() -> str:
    """Generate a URL-safe inbound webhook secret."""
    return secrets.token_urlsafe(24)


def _public_token(row: dict) -> dict:
    """Token row as the API returns it: the secret itself never leaves."""
    return {
        "target_type": row.get("target_type"),
        "target_id": row.get("target_id"),
        "workspace_id": row.get("workspace_id"),
        "webhook_path": f"/api/v1/webhooks/{row.get('token')}",
        "created_at": row.get("created_at"),
    }


def _active_rows(db: FirestoreDB, target_type: str, target_id: str) -> list[dict]:
    return [
        r for r in db.query(TOKENS, "target_id", str(target_id))
        if r.get("target_type") == target_type and r.get("active", True)
    ]


def issue_token(
    db: FirestoreDB,
    workspace_id: str,
    target_type: str,
    target_id: str,
    created_by: str | None = None,
) -> dict:
    """Return the target's active token, issuing one when it has none.

    One active token per target: issuing twice returns the same token
    instead of minting a second live secret.
    """
    if target_type not in TARGET_TYPES:
        raise ValueError(f"unknown target_type '{target_type}'")
    rows = _active_rows(db, target_type, target_id)
    if rows:
        return rows[0]
    row = {
        "id": new_id(),
        "token": _gen_token(),
        "workspace_id": str(workspace_id),
        "target_type": target_type,
        "target_id": str(target_id),
        "active": True,
        "created_by": created_by,
        "created_at": now_iso(),
    }
    db.add(TOKENS, row)
    return row


def sync_token(
    db: FirestoreDB,
    workspace_id: str,
    target_type: str,
    target_id: str,
    token: str,
) -> dict:
    """Point the target's token row at ``token`` (workflow tokens live
    on the workflow row too; this keeps the row the inbound endpoint
    reads in step)."""
    rows = _active_rows(db, target_type, target_id)
    if rows:
        row = rows[0]
        row["token"] = token
        row["active"] = True
        db.set(TOKENS, row["id"], row)
        for extra in rows[1:]:
            extra["active"] = False
            db.set(TOKENS, extra["id"], extra)
        return row
    row = {
        "id": new_id(),
        "token": token,
        "workspace_id": str(workspace_id),
        "target_type": target_type,
        "target_id": str(target_id),
        "active": True,
        "created_at": now_iso(),
    }
    db.add(TOKENS, row)
    return row


def rotate_token(
    db: FirestoreDB,
    workspace_id: str,
    target_type: str,
    target_id: str,
    created_by: str | None = None,
) -> dict:
    """Issue a new token for the target and invalidate the old one at
    once. The old token matches nothing after this returns."""
    if target_type not in TARGET_TYPES:
        raise ValueError(f"unknown target_type '{target_type}'")
    for row in _active_rows(db, target_type, target_id):
        row["active"] = False
        db.set(TOKENS, row["id"], row)
    row = {
        "id": new_id(),
        "token": _gen_token(),
        "workspace_id": str(workspace_id),
        "target_type": target_type,
        "target_id": str(target_id),
        "active": True,
        "created_by": created_by,
        "created_at": now_iso(),
    }
    db.add(TOKENS, row)
    return row


def find_token(db: FirestoreDB, token: str) -> dict | None:
    """The active token row for a token value. None when unknown or rotated out."""
    for row in db.query(TOKENS, "token", token):
        if row.get("active", True):
            return row
    return None


def payload_hash(payload) -> str:
    """Stable hash of a delivery payload (dict order does not matter)."""
    canonical = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def dedupe_key(token: str, payload) -> str:
    """Dedupe key for a delivery: one token plus one payload hash."""
    return hashlib.sha256(f"{token}:{payload_hash(payload)}".encode()).hexdigest()


def _parse_created_at(entry: dict) -> datetime | None:
    try:
        return datetime.fromisoformat((entry.get("created_at") or "").replace("Z", "+00:00"))
    except ValueError:
        return None


def find_recent_delivery(db: FirestoreDB, key: str) -> dict | None:
    """The inbound delivery logged under ``key`` inside the replay
    window, if one exists. Older deliveries do not count: the same
    payload after the window is a new delivery, not a replay."""
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=REPLAY_TOLERANCE_SECONDS)
    for entry in db.query(WEBHOOK_LOGS, "dedupe_key", key):
        if entry.get("direction") != "inbound":
            continue
        created = _parse_created_at(entry)
        if created is not None and created >= cutoff:
            return entry
    return None


def token_response(row: dict) -> dict:
    """What the issue/rotate endpoints return: the token once, plus the path."""
    out = _public_token(row)
    out["token"] = row.get("token")
    return out
