"""Schema version gate: stored schema_version vs the code that booted.

The document store has no DDL migrations, so "schema" here means the
shape of the stored documents (field names, meanings, invariants).
Every release that changes that shape in a way older code cannot read
bumps ``CURRENT_SCHEMA_VERSION`` and adds a migration step below.

The stored stamp lives in one doc, ``system_state/schema_version``,
on every storage backend (Firestore, SQLite, SQL, Mongo), because it
goes through the same document interface as everything else. It is
deliberately NOT in the deployment settings doc: that doc is filtered
to known keys and rewritten by setup/admin saves, which would wipe
the stamp.

Boot behaviour (wired in app/main.py):

- No stamp yet (fresh install, or an install from before this gate
  existed): stamp the current version. The two cases cannot be told
  apart, which is why the upgrade docs say back up first.
- Stored == current: serve. No write.
- Stored < current: run the migration steps in order, then stamp.
  A missing step refuses instead of stamping a lie.
- Stored > current: the data was written by newer code. Refuse to
  serve the API (503, /health stays up) rather than let old code
  misread or overwrite newer documents. This is the rollback guard:
  rolling the image back across a schema bump stops here instead of
  corrupting data. An operator who has checked the newer schema is
  readable by this code can set ``AGENTOS_ALLOW_NEWER_SCHEMA=true``
  to warn and serve anyway; the stamp is never lowered.
- Stored value is not a sane version: refuse with a message naming
  the doc to fix. Guessing here could stamp over real data.

A database that cannot be reached is a different failure: the check
fails open (the existing startup philosophy, a dead credential
degrades data endpoints, it does not brick the process) and the next
check retries. Only a proven too-new or invalid stamp blocks.
"""

import logging
import os
from typing import Any, Callable

from app.core.collections import SYSTEM_STATE

logger = logging.getLogger(__name__)

#: Bump when a release changes stored document shape in a way older
#: code cannot safely read, and add the step to MIGRATIONS.
CURRENT_SCHEMA_VERSION = 1

SCHEMA_DOC_ID = "schema_version"
ALLOW_NEWER_ENV = "AGENTOS_ALLOW_NEWER_SCHEMA"

#: Migration steps keyed by the version they produce: MIGRATIONS[2]
#: takes a store at schema 1 to schema 2. A step receives the db
#: handle and must be idempotent: a crash mid-migration re-runs it on
#: next boot, because the stamp only moves after every step passes.
MIGRATIONS: dict[int, Callable[[Any], None]] = {}


class SchemaGateError(RuntimeError):
    """The stored schema cannot be served by this code."""


def _allow_newer(override: bool | None = None) -> bool:
    if override is not None:
        return override
    return os.environ.get(ALLOW_NEWER_ENV, "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def parse_stored_version(doc: dict | None) -> int | None:
    """The stored schema version, or None when never stamped.

    Raises SchemaGateError on a value that is present but not a sane
    version (bool, negative, non-numeric string): that doc was
    hand-edited or corrupted, and silently restamping could hide a
    store this code does not understand.
    """
    if not doc:
        return None
    raw = doc.get("schema_version")
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise SchemaGateError(
            f"Stored schema_version is {raw!r}, not a version number. "
            f"Fix the {SYSTEM_STATE}/{SCHEMA_DOC_ID} document, or delete "
            "it to restamp on next boot (back up first)."
        )
    try:
        version = int(raw)
    except (TypeError, ValueError):
        raise SchemaGateError(
            f"Stored schema_version is {raw!r}, not a version number. "
            f"Fix the {SYSTEM_STATE}/{SCHEMA_DOC_ID} document, or delete "
            "it to restamp on next boot (back up first)."
        ) from None
    if str(raw).strip() != str(version) or version < 0:
        raise SchemaGateError(
            f"Stored schema_version is {raw!r}, not a version number. "
            f"Fix the {SYSTEM_STATE}/{SCHEMA_DOC_ID} document, or delete "
            "it to restamp on next boot (back up first)."
        )
    return version


def _too_new_error(stored: int) -> SchemaGateError:
    return SchemaGateError(
        f"Stored data is at schema_version {stored}, but this AgentOS "
        f"code only supports up to {CURRENT_SCHEMA_VERSION}. The data "
        "was written by a newer release. Upgrade AgentOS to a release "
        "that supports that schema, or restore the backup taken before "
        "the upgrade. Rolling back across a schema change without "
        "restoring is refused on purpose: old code misreading newer "
        f"documents corrupts them. Set {ALLOW_NEWER_ENV}=true only if "
        "you have verified this code can read the newer schema."
    )


def check_schema(db, allow_newer: bool | None = None) -> dict:
    """Read-only gate verdict for the request path and /ready.

    Returns ``{"status": ..., "stored": int|None, "supported": int}``
    where status is ``ok`` (serve), ``unstamped`` (serve; the boot
    stamp is pending), ``needs_migration`` (stored older, boot
    migration has not caught up yet), ``too_new`` or ``invalid``
    (refuse). Never writes, never raises for a gate verdict; a db
    error propagates so the caller can fail open.
    """
    doc = db.get(SYSTEM_STATE, SCHEMA_DOC_ID)
    try:
        stored = parse_stored_version(doc)
    except SchemaGateError as exc:
        return {
            "status": "invalid",
            "stored": None,
            "supported": CURRENT_SCHEMA_VERSION,
            "detail": str(exc),
        }
    if stored is None or stored == 0:
        return {
            "status": "unstamped",
            "stored": stored,
            "supported": CURRENT_SCHEMA_VERSION,
        }
    if stored > CURRENT_SCHEMA_VERSION:
        if _allow_newer(allow_newer):
            return {
                "status": "ok",
                "stored": stored,
                "supported": CURRENT_SCHEMA_VERSION,
                "detail": (
                    f"schema_version {stored} is newer than supported "
                    f"{CURRENT_SCHEMA_VERSION}; serving anyway because "
                    f"{ALLOW_NEWER_ENV} is set"
                ),
            }
        return {
            "status": "too_new",
            "stored": stored,
            "supported": CURRENT_SCHEMA_VERSION,
            "detail": str(_too_new_error(stored)),
        }
    if stored < CURRENT_SCHEMA_VERSION:
        return {
            "status": "needs_migration",
            "stored": stored,
            "supported": CURRENT_SCHEMA_VERSION,
        }
    return {"status": "ok", "stored": stored, "supported": CURRENT_SCHEMA_VERSION}


def stamp_schema(db, app_version: str, previous: int | None) -> None:
    """Write the current schema stamp, keeping where it came from."""
    from app.core.db import now_iso

    db.set(
        SYSTEM_STATE,
        SCHEMA_DOC_ID,
        {
            "schema_version": CURRENT_SCHEMA_VERSION,
            "app_version": app_version,
            "previous_schema_version": previous,
            "stamped_at": now_iso(),
        },
    )


def migrate_and_stamp(db, app_version: str, allow_newer: bool | None = None) -> dict:
    """Boot-time gate: migrate if older, stamp, refuse if newer.

    Returns the verdict dict. Raises SchemaGateError when the store
    must not be served by this code (too new, invalid, or a migration
    step is missing). A db error propagates; the caller logs and
    retries next boot, and the request-path check fails open meanwhile.
    """
    doc = db.get(SYSTEM_STATE, SCHEMA_DOC_ID)
    stored = parse_stored_version(doc)
    if stored is not None and stored > CURRENT_SCHEMA_VERSION:
        if _allow_newer(allow_newer):
            logger.warning(
                "schema_version %s is newer than supported %s; serving "
                "anyway because %s is set. Stamp left untouched.",
                stored,
                CURRENT_SCHEMA_VERSION,
                ALLOW_NEWER_ENV,
            )
            return {
                "status": "ok",
                "stored": stored,
                "supported": CURRENT_SCHEMA_VERSION,
            }
        raise _too_new_error(stored)
    if stored == CURRENT_SCHEMA_VERSION:
        return {"status": "ok", "stored": stored, "supported": CURRENT_SCHEMA_VERSION}
    # Unstamped (None/0) or older: run each step up to current. There
    # are no steps below version 1, so a pre-gate install just stamps.
    start = stored or 0
    for target in range(max(start, 1) + 1, CURRENT_SCHEMA_VERSION + 1):
        step = MIGRATIONS.get(target)
        if step is None:
            raise SchemaGateError(
                f"No migration step to schema_version {target} in this "
                "code, so the store at "
                f"{start} cannot be upgraded by it. Upgrade through "
                "the intermediate release that ships that step, or "
                "restore a backup this code supports."
            )
        logger.info("Migrating stored schema %s -> %s", target - 1, target)
        step(db)
    stamp_schema(db, app_version, previous=stored)
    logger.info(
        "Schema stamp: %s -> %s (app %s)",
        stored,
        CURRENT_SCHEMA_VERSION,
        app_version,
    )
    return {
        "status": "stamped",
        "stored": CURRENT_SCHEMA_VERSION,
        "supported": CURRENT_SCHEMA_VERSION,
        "previous": stored,
    }
