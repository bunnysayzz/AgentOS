"""Key rotation (batch 12, #447): dual-key overlap everywhere.

- API keys: rotate mints a new key with the same scopes and gives
  the old key a grace expiry. Both work during grace; after it the
  old key fails verify even if nobody revoked it. Revoke is still
  instant when a key leaks.
- Encryption key: ENCRYPTION_KEY is current, ENCRYPTION_KEY_PREVIOUS
  decrypts only (key_provider MultiFernet). Re-encryption walks the
  stored Fernet values and rotates them onto the current key, so the
  previous key can then be removed.
- JWT: SECRET_KEY signs with a kid, SECRET_KEY_PREVIOUS verifies
  only (core/security). Status here reports fingerprints, never keys.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

from app.core.collections import ALL_COLLECTIONS, API_KEYS
from app.core.config import settings
from app.core.db import AnyDB, now_iso

_SKIP_COLLECTIONS = {
    "sessions", "sso_states", "scheduler_claims", "idempotency_keys",
    "log_events", "log_outbox", "log_dead_letters", "audit_logs",
    "admin_audit", "activity_log", "telemetry_events",
}
_SCOPES = ("secret", "provider-config", "totp")


def _fingerprint(value: str) -> str | None:
    if not value:
        return None
    return hashlib.sha256(
        f"agentos-key-fingerprint:{value}".encode()
    ).hexdigest()[:16]


def rotation_status(db: AnyDB | None = None) -> dict:
    return {
        "encryption": {
            "current_fingerprint": _fingerprint(settings.ENCRYPTION_KEY),
            "previous_configured": bool(
                (settings.ENCRYPTION_KEY_PREVIOUS or "").strip()
            ),
            "previous_fingerprint": _fingerprint(
                (settings.ENCRYPTION_KEY_PREVIOUS or "").strip()
            ),
            "note": "Set ENCRYPTION_KEY to the new key and "
                    "ENCRYPTION_KEY_PREVIOUS to the old one, run "
                    "re-encryption, then remove the previous key.",
        },
        "jwt": {
            "current_kid": settings.SECRET_KEY_KID or "current",
            "previous_kid": (
                (settings.SECRET_KEY_PREVIOUS_KID or "previous")
                if (settings.SECRET_KEY_PREVIOUS or "").strip() else None
            ),
            "previous_configured": bool(
                (settings.SECRET_KEY_PREVIOUS or "").strip()
            ),
            "note": "New tokens carry the current kid. Previous-key "
                    "tokens verify until they expire; remove "
                    "SECRET_KEY_PREVIOUS after the longest token life.",
        },
        "api_keys": {
            "note": "Rotate from API Keys: new key now, old key works "
                    "until its grace expiry, then fails. Revoke is instant.",
        },
    }


async def rotate_api_key(db: AnyDB, key_id: str, user_id: str,
                         grace_hours: int = 24) -> tuple[dict, str, dict]:
    """Mint the replacement, stamp the old key with grace expiry.
    Returns (new_row, full_key, old_row)."""
    from app.schemas.user import ApiKeyCreate
    from app.services import api_key_service

    grace_hours = max(0, min(int(grace_hours), 24 * 7))
    old = await api_key_service.get_api_key_by_id(db, str(key_id), str(user_id))
    if old is None:
        raise api_key_service.ApiKeyNotFoundError()
    if not old.get("is_active"):
        raise api_key_service.ApiKeyError(
            "This key is already revoked. Create a new key instead.",
            status_code=400,
        )
    scopes = api_key_service.parse_key_scopes(old.get("scopes"))
    # The replacement inherits the old key's expiry: rotation must
    # not quietly turn a 90 day key into a never-expiring one.
    raw_expires = old.get("expires_at")
    expires_at = None
    if raw_expires:
        try:
            expires_at = datetime.fromisoformat(
                str(raw_expires).replace("Z", "+00:00"))
        except ValueError:
            expires_at = None
        if expires_at is not None and expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
    now_utc = datetime.now(timezone.utc)
    # create_api_key rejects a past expiry, so a key that already
    # expired is created plain and stamped with the old expiry
    # below: the replacement is born expired, not resurrected.
    create_expires = (
        expires_at if expires_at is not None and expires_at > now_utc
        else None
    )
    new_row, full_key = await api_key_service.create_api_key(
        db, str(user_id),
        ApiKeyCreate(
            name=str(old.get("name") or "API key"),
            scopes=sorted(scopes) if scopes is not None else ["read", "write"],
            expires_at=create_expires,
        ),
    )
    if raw_expires and create_expires is None:
        new_row["expires_at"] = raw_expires
    now = datetime.now(timezone.utc)
    old["grace_expires_at"] = (now + timedelta(hours=grace_hours)).isoformat()
    old["rotated_to"] = str(new_row["id"])
    old["rotated_at"] = now.isoformat()
    db.set(API_KEYS, old["id"], old)
    new_row["rotated_from"] = str(old["id"])
    db.set(API_KEYS, new_row["id"], new_row)
    return new_row, full_key, old


def _rotate_value(value: str) -> str | None:
    """Re-encrypt one Fernet value onto the current key, or None
    when it is not a Fernet value in any known scope."""
    from cryptography.fernet import InvalidToken

    from app.services.key_provider import LocalKeyProvider

    provider = LocalKeyProvider()
    prefix = ""
    token = value
    if value.startswith("fernet:"):
        prefix, token = "fernet:", value[len("fernet:"):]
    elif not value.startswith("gAAAA"):
        return None
    for scope in _SCOPES:
        fernet = provider._fernet(scope)
        try:
            plain = fernet.decrypt(token.encode())
        except (InvalidToken, ValueError):
            continue
        # Encrypt with current only: _derive, not the MultiFernet.
        current = provider._derive(scope, settings.ENCRYPTION_KEY)
        return prefix + current.encrypt(plain).decode()
    return None


def _rotate_in(value, counter: list[int]):
    if isinstance(value, str):
        rotated = _rotate_value(value)
        if rotated is not None and rotated != value:
            counter[0] += 1
            return rotated
        return value
    if isinstance(value, dict):
        return {k: _rotate_in(v, counter) for k, v in value.items()}
    if isinstance(value, list):
        return [_rotate_in(v, counter) for v in value]
    return value


def reencrypt_all(db: AnyDB, dry_run: bool = True) -> dict:
    """Rotate every stored Fernet value onto the current key.

    Dry run counts without writing. Values that decrypt under the
    previous key (or current) in any scope are rewritten with the
    current key; anything else is left untouched and uncounted.
    """
    per_collection: dict[str, int] = {}
    total = 0
    rows_changed = 0
    for coll in sorted(ALL_COLLECTIONS - _SKIP_COLLECTIONS):
        changed_here = 0
        for row in db.query(coll):
            counter = [0]
            new_row = _rotate_in(dict(row), counter)
            if counter[0]:
                changed_here += counter[0]
                rows_changed += 1
                if not dry_run:
                    new_row["updated_at"] = now_iso()
                    db.set(coll, str(row["id"]), new_row)
        if changed_here:
            per_collection[coll] = changed_here
            total += changed_here
    return {
        "dry_run": dry_run,
        "values_rotated": total,
        "rows_changed": rows_changed,
        "per_collection": per_collection,
        "previous_configured": bool(
            (settings.ENCRYPTION_KEY_PREVIOUS or "").strip()
        ),
        "note": (
            "Dry run only, nothing written. Run again with dry_run=false."
            if dry_run else
            "Values now decrypt with the current key. Verify, then "
            "remove ENCRYPTION_KEY_PREVIOUS and restart."
        ),
    }
