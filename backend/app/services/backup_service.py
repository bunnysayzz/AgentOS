"""Instance backup and restore with a checksummed manifest.

One JSON file holds every collection the app owns, minus the
ephemeral rows that must never come back from a restore (sessions,
SSO states, scheduler claims, idempotency keys, queued run jobs,
account-security
one-time codes). Each collection carries a SHA-256 over its
canonical JSON, and the manifest carries a checksum over those, so
a truncated or edited backup fails verification before anything is
written.

Encrypted values stay encrypted in the backup. That means the
backup is only as useful as the ENCRYPTION_KEY that made it: the
manifest stores a short fingerprint of that key (never the key),
restore refuses a fingerprint mismatch unless forced, and losing
the key means stored provider keys and secrets cannot be
decrypted, backup or not. Keep the key in a password manager,
separate from the backup file. See docs/BACKUP.md.
"""

import hashlib
import json
import os

from app.core.collections import (
    ACCOUNT_SECURITY,
    CONNECTOR_APPROVALS,
    CONNECTOR_OAUTH_APPS,
    CONNECTOR_OAUTH_STATES,
    ALL_COLLECTIONS,
    IDEMPOTENCY_KEYS,
    LOG_DEAD_LETTERS,
    LOG_OUTBOX,
    RUN_QUEUE,
    SCHEDULER_CLAIMS,
    SESSIONS,
    SSO_STATES,
    SYSTEM_STATE,
)
from app.core.config import settings
from app.core.db import AnyDB, now_iso

BACKUP_FORMAT = "agentos-backup"
BACKUP_VERSION = 1

# Never backed up, never restored: live sessions and one-time codes
# resurrecting from an old file would hand back access that was
# already revoked or spent.
EXCLUDED_COLLECTIONS = frozenset({
    SESSIONS,
    SSO_STATES,
    SCHEDULER_CLAIMS,
    IDEMPOTENCY_KEYS,
    LOG_DEAD_LETTERS,
    LOG_OUTBOX,
    RUN_QUEUE,
    ACCOUNT_SECURITY,
    SYSTEM_STATE,
    # A pending connector write restored from an old backup would
    # run long after the moment it was approved for.
    CONNECTOR_APPROVALS,
    # Host OAuth app secrets never leave in an export, even encrypted
    # (#415); the host re-sets the app after a restore (env unaffected).
    # Flow states are one-time codes, like SSO_STATES.
    CONNECTOR_OAUTH_APPS,
    CONNECTOR_OAUTH_STATES,
    # Pending log delivery resurrecting from an old backup would
    # re-send stale events to sinks.
    LOG_OUTBOX,
    LOG_DEAD_LETTERS,
})

BACKUP_COLLECTIONS = tuple(sorted(ALL_COLLECTIONS - EXCLUDED_COLLECTIONS))


class BackupError(ValueError):
    """A backup that cannot be verified or restored."""


def key_fingerprint() -> str:
    """Short fingerprint of the current ENCRYPTION_KEY, never the key."""
    digest = hashlib.sha256(
        f"agentos-key-fingerprint:{settings.ENCRYPTION_KEY}".encode()
    ).hexdigest()
    return digest[:16]


def _canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()


def _collection_checksum(rows: list) -> str:
    ordered = sorted(rows, key=lambda r: str((r or {}).get("id") or ""))
    return hashlib.sha256(_canonical(ordered)).hexdigest()


def create_backup(db: AnyDB, created_by: str | None = None) -> dict:
    """Snapshot every backup collection into one manifest dict."""
    collections: dict[str, list] = {}
    manifest_collections: dict[str, dict] = {}
    total = 0
    for name in BACKUP_COLLECTIONS:
        # Explicit, not just set subtraction: host OAuth secrets and
        # flow states never enter an export (#415), even encrypted.
        if name in (CONNECTOR_OAUTH_APPS, CONNECTOR_OAUTH_STATES):
            continue
        rows = db.query(name)
        rows = sorted(rows, key=lambda r: str(r.get("id") or ""))
        collections[name] = rows
        manifest_collections[name] = {
            "count": len(rows),
            "sha256": _collection_checksum(rows),
        }
        total += len(rows)
    manifest = {
        "format": BACKUP_FORMAT,
        "version": BACKUP_VERSION,
        "app_version": settings.VERSION,
        "created_at": now_iso(),
        "created_by": str(created_by) if created_by else None,
        "encryption_key_fingerprint": key_fingerprint(),
        "collections": manifest_collections,
        "total_rows": total,
        "excluded_collections": sorted(EXCLUDED_COLLECTIONS),
    }
    manifest["sha256"] = hashlib.sha256(_canonical(manifest_collections)).hexdigest()
    backup = {"manifest": manifest, "collections": collections}
    try:
        db.set(SYSTEM_STATE, "last_backup", {
            "id": "last_backup",
            "created_at": manifest["created_at"],
            "created_by": manifest["created_by"],
            "total_rows": total,
            "sha256": manifest["sha256"],
        })
    except Exception:
        pass  # the backup file is the product, the marker is a hint
    return backup


def backup_status(db: AnyDB) -> dict:
    """What the Admin page shows: key fingerprint, last backup, guidance."""
    last = db.get(SYSTEM_STATE, "last_backup") or {}
    scheduled_last = db.get(SYSTEM_STATE, "last_scheduled_backup") or {}
    return {
        "scheduled": scheduled_backup_config(),
        "last_scheduled_backup_at": scheduled_last.get("created_at"),
        "last_scheduled_backup_path": scheduled_last.get("path"),
        "encryption_key_fingerprint": key_fingerprint(),
        "app_version": settings.VERSION,
        "collections": list(BACKUP_COLLECTIONS),
        "excluded_collections": sorted(EXCLUDED_COLLECTIONS),
        "last_backup_at": last.get("created_at"),
        "last_backup_rows": last.get("total_rows"),
        "key_recovery": (
            "Backups keep secrets encrypted. Store ENCRYPTION_KEY in a "
            "password manager, separate from the backup file. Without "
            "that exact key, restored provider keys and secrets cannot "
            "be decrypted and must be entered again."
        ),
    }


def verify_backup(backup) -> dict:
    """Check a backup dict without writing anything.

    Returns a report; ``ok`` is False with ``problems`` naming every
    failed check. A key fingerprint mismatch is reported separately
    from corruption: the file can be intact and still useless for
    secrets on this install.
    """
    problems: list[str] = []
    if not isinstance(backup, dict):
        return {"ok": False, "problems": ["backup is not a JSON object"]}
    manifest = backup.get("manifest") or {}
    collections = backup.get("collections")
    if manifest.get("format") != BACKUP_FORMAT:
        problems.append("manifest format is not agentos-backup")
    if manifest.get("version") != BACKUP_VERSION:
        problems.append(f"unsupported backup version {manifest.get('version')!r}")
    if not isinstance(collections, dict):
        problems.append("collections missing")
        collections = {}
    manifest_collections = manifest.get("collections") or {}
    counts: dict[str, int] = {}
    for name, rows in collections.items():
        if name in EXCLUDED_COLLECTIONS:
            problems.append(f"excluded collection present: {name}")
            continue
        if name not in ALL_COLLECTIONS:
            problems.append(f"unknown collection: {name}")
            continue
        if not isinstance(rows, list):
            problems.append(f"{name} is not a list")
            continue
        counts[name] = len(rows)
        expected = (manifest_collections.get(name) or {}).get("sha256")
        if expected != _collection_checksum(rows):
            problems.append(f"checksum mismatch: {name}")
        expected_count = (manifest_collections.get(name) or {}).get("count")
        if expected_count != len(rows):
            problems.append(f"count mismatch: {name}")
    for name in manifest_collections:
        if name not in collections:
            problems.append(f"collection missing from backup: {name}")
    if manifest.get("sha256") != hashlib.sha256(
        _canonical(manifest_collections)
    ).hexdigest():
        problems.append("manifest checksum mismatch")
    fingerprint = manifest.get("encryption_key_fingerprint")
    return {
        "ok": not problems,
        "problems": problems,
        "app_version": manifest.get("app_version"),
        "created_at": manifest.get("created_at"),
        "total_rows": sum(counts.values()),
        "counts": counts,
        "encryption_key_fingerprint": fingerprint,
        "key_matches_this_install": fingerprint == key_fingerprint(),
    }


def restore_backup(
    db: AnyDB,
    backup,
    *,
    mode: str = "merge",
    force_key_mismatch: bool = False,
) -> dict:
    """Restore a verified backup. ``merge`` upserts rows by id;
    ``replace`` first deletes every current row in the backed-up
    collections. Excluded collections are never touched either way.
    """
    if mode not in ("merge", "replace"):
        raise BackupError("mode must be merge or replace")
    report = verify_backup(backup)
    if not report["ok"]:
        raise BackupError(
            "backup failed verification: " + "; ".join(report["problems"][:5])
        )
    if not report["key_matches_this_install"] and not force_key_mismatch:
        raise BackupError(
            "This backup was made with a different ENCRYPTION_KEY "
            f"(fingerprint {report['encryption_key_fingerprint']}, this "
            f"install is {key_fingerprint()}). Restoring it would leave "
            "provider keys and secrets undecryptable. Set the original "
            "ENCRYPTION_KEY first, or force the restore and re-enter "
            "every secret afterwards."
        )
    collections = backup["collections"]
    restored: dict[str, int] = {}
    deleted = 0
    for name in BACKUP_COLLECTIONS:
        rows = collections.get(name)
        if rows is None:
            continue
        if mode == "replace":
            for row in db.query(name):
                db.delete(name, row["id"])
                deleted += 1
        for row in rows:
            if isinstance(row, dict) and row.get("id"):
                db.set(name, str(row["id"]), dict(row))
        restored[name] = len(rows)
    return {
        "mode": mode,
        "restored": restored,
        "total_rows": sum(restored.values()),
        "deleted_rows": deleted,
        "key_matches_this_install": report["key_matches_this_install"],
    }


def scheduled_backup_config() -> dict:
    """Operator schedule from env, as the Admin page shows it."""
    interval = float(settings.AGENTOS_BACKUP_INTERVAL_HOURS or 0)
    return {
        "enabled": interval > 0,
        "interval_hours": interval,
        "directory": settings.AGENTOS_BACKUP_DIR or None,
        "keep": max(1, int(settings.AGENTOS_BACKUP_KEEP or 7)),
        "note": (
            "Scheduled backups write to AGENTOS_BACKUP_DIR. That "
            "directory must be durable storage you control; on an "
            "ephemeral host the files vanish on deploy."
            if interval > 0
            else "Set AGENTOS_BACKUP_INTERVAL_HOURS and "
            "AGENTOS_BACKUP_DIR to enable scheduled backups."
        ),
    }


def maybe_run_scheduled_backup(db: AnyDB, now=None) -> dict:
    """Write a scheduled backup when due. Never raises.

    Due means the interval passed since the last scheduled run
    recorded in system_state, so restarts and extra scheduler
    processes do not each write one. The file is the same
    checksummed backup the manual download produces; old files
    beyond the keep count are pruned, newest first.
    """
    from datetime import datetime, timedelta, timezone
    from pathlib import Path

    config = scheduled_backup_config()
    if not config["enabled"]:
        return {"skipped": True, "reason": "disabled"}
    if not config["directory"]:
        return {"skipped": True, "reason": "AGENTOS_BACKUP_DIR not set"}
    now = now or datetime.now(timezone.utc)
    try:
        last = db.get(SYSTEM_STATE, "last_scheduled_backup") or {}
        last_at = last.get("created_at")
        if last_at:
            parsed = datetime.fromisoformat(str(last_at).replace("Z", "+00:00"))
            if now - parsed < timedelta(hours=config["interval_hours"]):
                return {"skipped": True, "reason": "not due", "last_at": last_at}
        backup = create_backup(db, created_by="scheduler")
        directory = Path(config["directory"])
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        stamp = now.strftime("%Y%m%dT%H%M%SZ")
        path = directory / f"agentos-backup-{stamp}.json"
        # Backup rows carry password hashes and encrypted secrets
        # (values stay encrypted, fingerprint guards restore), so
        # the file is owner-only from creation, never world-readable
        # even briefly.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(backup, default=str))
        except BaseException:
            try:
                os.close(fd)
            except OSError:
                pass
            raise
        files = sorted(directory.glob("agentos-backup-*.json"), reverse=True)
        pruned = 0
        for old in files[config["keep"]:]:
            try:
                old.unlink()
                pruned += 1
            except OSError:
                pass
        record = {
            "id": "last_scheduled_backup",
            "created_at": backup["manifest"]["created_at"],
            "path": str(path),
            "total_rows": backup["manifest"]["total_rows"],
            "sha256": backup["manifest"]["sha256"],
            "pruned": pruned,
        }
        db.set(SYSTEM_STATE, "last_scheduled_backup", record)
        return {"skipped": False, **record}
    except Exception as exc:  # noqa: BLE001 - scheduler must not die on backup
        return {"skipped": True, "reason": f"backup failed: {exc}"}
