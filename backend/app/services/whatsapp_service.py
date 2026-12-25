"""WhatsApp Meta Cloud API webhook (batch 12, #447).

Meta expects a fast ack: verify the signature, dedupe by message id,
store the event as queued, return 200. No LLM or tool work runs in
the webhook handler, that synchronous shape is what makes WhatsApp
connectors lag and duplicate under Meta retries.

Credentials live on the connector connection (encrypted, write-only):
phone_number_id, access_token, app_secret, webhook_verify_token.
Host env WHATSAPP_APP_SECRET / WHATSAPP_WEBHOOK_VERIFY_TOKEN are the
fallback when a connection does not carry its own.
"""

from __future__ import annotations

import hashlib
import hmac
import json

from app.core.collections import CONNECTOR_CONNECTIONS, WHATSAPP_EVENTS
from app.core.config import settings
from app.core.db import AnyDB, stamp


class WhatsAppError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        self.message = message
        self.status_code = status_code
        super().__init__(message)


def _connection_credentials(db: AnyDB, connection_id: str) -> tuple[dict, dict]:
    row = db.get(CONNECTOR_CONNECTIONS, str(connection_id))
    if row is None or row.get("deleted_at") or row.get("connector_id") != "whatsapp":
        raise WhatsAppError("WhatsApp connection not found.", status_code=404)
    from app.services import connector_service

    return row, connector_service._decrypt_credentials(row)


def verify_challenge(db: AnyDB, connection_id: str, mode: str,
                     token: str, challenge: str) -> str:
    """Meta subscription handshake: echo the challenge only when the
    verify token matches this connection (or the host fallback)."""
    _row, creds = _connection_credentials(db, connection_id)
    expected = (creds.get("webhook_verify_token")
                or settings.WHATSAPP_WEBHOOK_VERIFY_TOKEN or "")
    if mode != "subscribe" or not expected or not hmac.compare_digest(
        str(token or ""), str(expected)
    ):
        raise WhatsAppError("Webhook verification failed.", status_code=403)
    return challenge


def verify_signature(db: AnyDB, connection_id: str, raw_body: bytes,
                     signature_header: str | None) -> dict:
    """Check X-Hub-Signature-256 against the app secret. Returns the
    connection row. No secret configured means refuse, never accept
    unsigned events."""
    row, creds = _connection_credentials(db, connection_id)
    secret = creds.get("app_secret") or settings.WHATSAPP_APP_SECRET or ""
    if not secret:
        raise WhatsAppError(
            "WhatsApp app secret is not configured for this connection, "
            "so webhook events cannot be verified and are refused.",
            status_code=503,
        )
    header = str(signature_header or "")
    if not header.startswith("sha256="):
        raise WhatsAppError("Missing webhook signature.", status_code=403)
    expected = hmac.new(
        str(secret).encode(), raw_body, hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(header[len("sha256="):], expected):
        raise WhatsAppError("Webhook signature mismatch.", status_code=403)
    return row


def _event_ids(payload: dict) -> list[tuple[str, dict]]:
    """(dedupe id, summary) per message/status in a Meta payload."""
    out: list[tuple[str, dict]] = []
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            value = change.get("value") or {}
            for message in value.get("messages") or []:
                mid = str(message.get("id") or "")
                if mid:
                    out.append((f"msg:{mid}", {
                        "kind": "message",
                        "from": message.get("from"),
                        "type": message.get("type"),
                        "text": ((message.get("text") or {}).get("body")
                                 if isinstance(message.get("text"), dict) else None),
                        "timestamp": message.get("timestamp"),
                    }))
            for status in value.get("statuses") or []:
                sid = str(status.get("id") or "")
                state = str(status.get("status") or "")
                if sid and state:
                    out.append((f"status:{sid}:{state}", {
                        "kind": "status",
                        "status": state,
                        "recipient_id": status.get("recipient_id"),
                        "timestamp": status.get("timestamp"),
                    }))
    return out


def receive_webhook(db: AnyDB, connection_id: str, raw_body: bytes,
                    signature_header: str | None) -> dict:
    """Verify, dedupe, queue, ack. Processing happens elsewhere."""
    row = verify_signature(db, connection_id, raw_body, signature_header)
    try:
        payload = json.loads(raw_body.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        raise WhatsAppError("Webhook body is not JSON.", status_code=400)
    if not isinstance(payload, dict):
        raise WhatsAppError("Webhook body must be a JSON object.", status_code=400)
    queued = 0
    duplicates = 0
    for dedupe_id, summary in _event_ids(payload):
        event_id = hashlib.sha256(
            f"{connection_id}:{dedupe_id}".encode()
        ).hexdigest()[:40]
        claimed = db.set_if_absent(WHATSAPP_EVENTS, event_id, stamp({
            "id": event_id,
            "connection_id": str(connection_id),
            "workspace_id": str(row.get("workspace_id") or ""),
            "dedupe_id": dedupe_id,
            "status": "queued",
            "summary": summary,
        }))
        if claimed:
            queued += 1
        else:
            duplicates += 1
    if queued == 0 and duplicates == 0:
        # A signed payload with no messages/statuses (Meta test
        # events, other change fields): ack it, store nothing.
        return {"ok": True, "queued": 0, "duplicates": 0, "ignored": True}
    return {"ok": True, "queued": queued, "duplicates": duplicates}


def list_events(db: AnyDB, workspace_id: str, limit: int = 50) -> list[dict]:
    rows = [
        r for r in db.query(WHATSAPP_EVENTS, "workspace_id", str(workspace_id))
        if not r.get("deleted_at")
    ]
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return [
        {
            "id": r.get("id"),
            "connection_id": r.get("connection_id"),
            "status": r.get("status"),
            "summary": r.get("summary"),
            "created_at": r.get("created_at"),
        }
        for r in rows[: max(1, min(limit, 200))]
    ]
