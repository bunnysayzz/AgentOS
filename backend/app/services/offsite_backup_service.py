"""Offsite backup to S3-compatible storage (batch 12, #447).

The scheduled local backup only survives on durable disk. This ships
the same checksummed backup JSON to an S3-compatible bucket, gzipped
and Fernet-encrypted with the instance key, with a SHA-256 sidecar in
the object key record. Retention prunes old objects. Restore verify
downloads, decrypts and runs the normal backup verification without
writing anything.

Config: AGENTOS_OFFSITE_BACKUP_* env. Dedicated bucket and keys are
the right setup (separate account, object lock on the bucket), empty
fields fall back to the object-storage S3 settings. When nothing is
configured the status says so plainly and runs refuse; no fake
success, no silent local-only claim.
"""

from __future__ import annotations

import gzip
import hashlib
import json

from app.core.collections import SYSTEM_STATE
from app.core.config import settings
from app.core.db import AnyDB, now_iso


class OffsiteBackupError(RuntimeError):
    pass


def _resolved(db=None) -> dict:
    from app.services import object_storage

    storage = {}
    try:
        storage = object_storage.resolve_storage_settings(db)
    except Exception:
        storage = {}
    bucket = (settings.AGENTOS_OFFSITE_BACKUP_BUCKET or "").strip() or str(
        storage.get("s3_bucket_name") or ""
    )
    endpoint = (settings.AGENTOS_OFFSITE_BACKUP_ENDPOINT_URL or "").strip() or str(
        storage.get("s3_endpoint_url") or ""
    )
    region = (settings.AGENTOS_OFFSITE_BACKUP_REGION or "").strip() or str(
        storage.get("s3_region_name") or "us-east-1"
    )
    access_key = (settings.AGENTOS_OFFSITE_BACKUP_ACCESS_KEY_ID or "").strip() or str(
        storage.get("s3_access_key_id") or ""
    )
    secret = (settings.AGENTOS_OFFSITE_BACKUP_SECRET_ACCESS_KEY or "").strip()
    if not secret:
        try:
            secret = object_storage.resolve_storage_secret(db) or ""
        except Exception:
            secret = ""
    prefix = (settings.AGENTOS_OFFSITE_BACKUP_PREFIX or "agentos-backups/").strip("/")
    return {
        "enabled": bool(settings.AGENTOS_OFFSITE_BACKUP_ENABLED),
        "bucket": bucket,
        "endpoint_url": endpoint,
        "region": region,
        "access_key_id": access_key,
        "secret_configured": bool(secret),
        "_secret": secret,
        "prefix": prefix,
        "keep": max(1, int(settings.AGENTOS_OFFSITE_BACKUP_KEEP or 14)),
        "dedicated_bucket": bool((settings.AGENTOS_OFFSITE_BACKUP_BUCKET or "").strip()),
    }


def offsite_status(db: AnyDB) -> dict:
    cfg = _resolved(db)
    last = db.get(SYSTEM_STATE, "last_offsite_backup") or {}
    configured = bool(cfg["bucket"])
    return {
        "enabled": cfg["enabled"],
        "configured": configured,
        "bucket": cfg["bucket"] or None,
        "prefix": cfg["prefix"],
        "endpoint_url": cfg["endpoint_url"] or None,
        "region": cfg["region"],
        "secret_configured": cfg["secret_configured"],
        "dedicated_bucket": cfg["dedicated_bucket"],
        "keep": cfg["keep"],
        "last_backup_at": last.get("created_at"),
        "last_backup_key": last.get("key"),
        "last_backup_sha256": last.get("sha256"),
        "last_error": last.get("error"),
        "note": (
            "Offsite backups go to the bucket above, encrypted with the "
            "instance key. Use a separate account with object lock so a "
            "compromised host cannot delete history."
            if cfg["enabled"] and configured
            else "Set AGENTOS_OFFSITE_BACKUP_ENABLED=true and "
            "AGENTOS_OFFSITE_BACKUP_BUCKET (plus endpoint/keys for "
            "non-AWS S3) to enable offsite backups."
        ),
    }


def _storage(db, storage_override=None):
    if storage_override is not None:
        return storage_override
    cfg = _resolved(db)
    if not cfg["bucket"]:
        raise OffsiteBackupError(
            "No offsite bucket configured. Set AGENTOS_OFFSITE_BACKUP_BUCKET."
        )
    from app.services import object_storage

    resolved = {
        object_storage.ENDPOINT_KEY: cfg["endpoint_url"],
        object_storage.REGION_KEY: cfg["region"],
        object_storage.ACCESS_KEY_ID_KEY: cfg["access_key_id"],
        object_storage.ADDRESSING_KEY: "auto",
    }
    client = object_storage.build_s3_client(resolved, cfg["_secret"] or None)
    return object_storage.S3ObjectStorage(client, cfg["bucket"], "")


def _encrypt_blob(raw: bytes) -> bytes:
    from app.services import secret_service

    return secret_service.encrypt_value(
        gzip.compress(raw).decode("latin-1")
    ).encode()


def _decrypt_blob(blob: bytes) -> bytes:
    from app.services import secret_service

    plain = secret_service.decrypt_value(blob.decode())
    return gzip.decompress(plain.encode("latin-1"))


def run_offsite_backup(db: AnyDB, created_by: str | None = None,
                       storage_override=None) -> dict:
    """Create, encrypt, upload, prune. Raises on failure (the caller
    records it); the status row only advances on real success."""
    from app.services import backup_service

    cfg = _resolved(db)
    if storage_override is None and not cfg["enabled"]:
        raise OffsiteBackupError(
            "Offsite backup is disabled. Set AGENTOS_OFFSITE_BACKUP_ENABLED=true."
        )
    storage = _storage(db, storage_override)
    backup = backup_service.create_backup(db, created_by=created_by or "offsite")
    raw = json.dumps(backup, default=str).encode()
    blob = _encrypt_blob(raw)
    digest = hashlib.sha256(blob).hexdigest()
    stamp = backup["manifest"]["created_at"].replace(":", "").replace("-", "")[:15]
    key = f"{cfg['prefix']}/agentos-backup-{stamp}.json.gz.enc"
    storage.upload_file(key, blob, content_type="application/octet-stream")
    # Read back and verify the bytes that landed, not the bytes we
    # meant to send.
    landed = storage.get_file(key)
    if landed is None or hashlib.sha256(landed).hexdigest() != digest:
        raise OffsiteBackupError(
            "Offsite upload read-back checksum mismatch. The object at "
            f"{key} cannot be trusted."
        )
    pruned = prune_offsite_backups(db, storage_override=storage)
    record = {
        "id": "last_offsite_backup",
        "created_at": backup["manifest"]["created_at"],
        "key": key,
        "sha256": digest,
        "size_bytes": len(blob),
        "total_rows": backup["manifest"]["total_rows"],
        "pruned": pruned,
        "error": None,
    }
    db.set(SYSTEM_STATE, "last_offsite_backup", record)
    return {k: v for k, v in record.items() if k != "id"}


def list_offsite_backups(db: AnyDB, storage_override=None) -> list[str]:
    cfg = _resolved(db)
    storage = _storage(db, storage_override)
    keys = storage.list_keys(cfg["prefix"] + "/")
    return sorted(
        k for k in keys if k.endswith(".json.gz.enc")
    )


def prune_offsite_backups(db: AnyDB, storage_override=None) -> int:
    cfg = _resolved(db)
    storage = _storage(db, storage_override)
    keys = list_offsite_backups(db, storage_override=storage)
    pruned = 0
    for old in keys[: max(0, len(keys) - cfg["keep"])]:
        try:
            storage.delete_file(old)
            pruned += 1
        except Exception:
            pass
    return pruned


def verify_offsite_backup(db: AnyDB, key: str | None = None,
                          storage_override=None) -> dict:
    """Download, decrypt, verify checksums. Writes nothing."""
    from app.services import backup_service

    storage = _storage(db, storage_override)
    if not key:
        keys = list_offsite_backups(db, storage_override=storage)
        if not keys:
            raise OffsiteBackupError("No offsite backups found in the bucket.")
        key = keys[-1]
    blob = storage.get_file(key)
    if blob is None:
        raise OffsiteBackupError(f"Offsite backup {key} not found.")
    try:
        raw = _decrypt_blob(blob)
        backup = json.loads(raw.decode())
    except Exception as exc:
        return {"ok": False, "key": key,
                "error": f"Could not decrypt or parse: {exc.__class__.__name__}. "
                         "Wrong ENCRYPTION_KEY for this backup?"}
    report = backup_service.verify_backup(backup)
    return {"key": key, "sha256": hashlib.sha256(blob).hexdigest(),
            "size_bytes": len(blob), **report}


def maybe_run_offsite_backup(db: AnyDB, now=None) -> dict:
    """Scheduler hook: same cadence as the local scheduled backup.
    Never raises; failure is recorded in the status row."""
    cfg = _resolved(db)
    if not cfg["enabled"]:
        return {"skipped": True, "reason": "disabled"}
    interval = float(settings.AGENTOS_BACKUP_INTERVAL_HOURS or 0)
    if interval <= 0:
        return {"skipped": True,
                "reason": "AGENTOS_BACKUP_INTERVAL_HOURS not set"}
    from datetime import datetime, timedelta, timezone

    now = now or datetime.now(timezone.utc)
    last = db.get(SYSTEM_STATE, "last_offsite_backup") or {}
    last_at = last.get("created_at")
    if last_at:
        try:
            parsed = datetime.fromisoformat(str(last_at).replace("Z", "+00:00"))
            if now - parsed < timedelta(hours=interval):
                return {"skipped": True, "reason": "not due", "last_at": last_at}
        except ValueError:
            pass
    try:
        result = run_offsite_backup(db, created_by="scheduler")
        return {"skipped": False, **result}
    except Exception as exc:  # noqa: BLE001 - scheduler must not die
        try:
            db.set(SYSTEM_STATE, "last_offsite_backup", {
                **last, "id": "last_offsite_backup",
                "error": str(exc)[:500], "error_at": now_iso(),
            })
        except Exception:
            pass
        return {"skipped": True, "reason": f"offsite backup failed: {exc}"}
