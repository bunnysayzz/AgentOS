"""Artifact Store service - versioned asset tracking (Firestore-backed)."""

import hashlib
import json

from app.core import deployment
from app.core.collections import ARTIFACTS
from app.core.db import AnyDB, now_iso, stamp
from app.schemas.artifact import ArtifactCreate, ArtifactUpdate
from app.services import object_storage


def artifact_max_size_bytes(db) -> int:
    """The artifact size cap in bytes, from the deployment setting
    (default 10 MB). A bad value falls back to the default, never to
    unlimited: a cap of 0 or less means the default, not no cap."""
    try:
        mb = float(deployment.effective_values(db).get("artifact_max_size_mb", 10))
    except (TypeError, ValueError):
        mb = 10.0
    if mb <= 0:
        mb = 10.0
    return int(mb * 1024 * 1024)


def _content_size_bytes(artifact_in, data: bytes | None) -> int:
    """Bytes this artifact would store: the raw data when given, else the
    metadata payload (the only content the register-only API path carries)."""
    if data is not None:
        return len(data)
    metadata = getattr(artifact_in, "metadata", None)
    if metadata:
        return len(json.dumps(metadata, default=str).encode("utf-8"))
    return 0


# ─── Errors ──────────────────────────────────────────


class ArtifactError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        self.message = message
        self.status_code = status_code
        super().__init__(self.message)


class ArtifactNotFoundError(ArtifactError):
    def __init__(self):
        super().__init__("Artifact not found", status_code=404)


# ─── Helpers ─────────────────────────────────────────


def _compute_checksum(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _build_storage_path(workspace_id: str, name: str, version: int) -> str:
    """Build an unguessable storage path for an artifact version.

    UUID key, never name-derived: two artifacts with the same name
    must not overwrite each other, and the key must not be
    guessable from the display name.
    """
    import uuid

    return f"workspaces/{workspace_id}/artifacts/{uuid.uuid4()}/v{version}"



_EXTENSION_CONTENT_TYPES = {
    "pdf": "application/pdf", "json": "application/json",
    "md": "text/markdown", "csv": "text/csv", "html": "text/html",
    "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
    "gif": "image/gif", "svg": "image/svg+xml", "zip": "application/zip",
    "txt": "text/plain", "yaml": "text/yaml", "yml": "text/yaml",
}


def infer_content_type(name: str | None, declared: str | None) -> str | None:
    """Declared type, healed by the file extension (#494).

    A .pdf stored as text/plain breaks preview/download typing.
    The extension wins over a generic or plain-text declaration;
    an explicit specific type stays.
    """
    ext = (name or "").rsplit(".", 1)[-1].lower() if "." in (name or "") else ""
    inferred = _EXTENSION_CONTENT_TYPES.get(ext)
    if inferred and declared in (
        None, "", "text/plain", "application/octet-stream",
    ) and inferred != "text/plain":
        return inferred
    return declared


# ─── CRUD ────────────────────────────────────────────


async def create_artifact(
    db: AnyDB,
    workspace_id: str,
    artifact_in: ArtifactCreate,
    data: bytes | None = None,
) -> dict:
    """Register a new artifact (version 1). Optionally compute checksum from data.

    Content over the artifact_max_size_mb deployment setting is rejected
    with a 400 before anything is stored.

    When bytes are provided they are stored in the configured object
    backend (local disk by default, any S3-compatible bucket when the
    operator picked one) and the artifact records which backend holds
    them, so switching backends later never orphans the bytes.
    """
    limit = artifact_max_size_bytes(db)
    if _content_size_bytes(artifact_in, data) > limit:
        raise ArtifactError(
            f"Artifact exceeds the {limit // (1024 * 1024)} MB size limit set in Admin Settings.",
            status_code=400,
        )
    # A .pdf named artifact stored as text/plain (#494) breaks
    # preview/download typing. The extension wins over a generic
    # or plain-text declaration; an explicit specific type stays.
    content_type = infer_content_type(artifact_in.name, artifact_in.content_type)
    checksum = _compute_checksum(data) if data else None
    storage_backend = None
    storage_path = _build_storage_path(str(workspace_id), artifact_in.name, 1)
    if data:
        storage_backend, storage = object_storage.get_object_storage(db)
        storage.upload_file(storage_path, data, content_type)
    artifact = stamp({
        "workspace_id": str(workspace_id),
        "name": artifact_in.name,
        "content_type": content_type,
        "storage_path": storage_path,
        "size_bytes": len(data) if data else 0,
        "checksum": checksum,
        "artifact_metadata": artifact_in.metadata,
        "version": 1,
    })
    if getattr(artifact_in, "run_id", None):
        # The run link: which run produced this artifact. Rows written
        # before this field existed have no key at all.
        artifact["run_id"] = str(artifact_in.run_id)
    if storage_backend is not None:
        artifact["storage_backend"] = storage_backend
    db.add(ARTIFACTS, artifact)
    return artifact


async def get_artifact_by_id(db: AnyDB, artifact_id: str) -> dict | None:
    artifact = db.get(ARTIFACTS, str(artifact_id))
    if artifact is None or artifact.get("deleted_at"):
        return None
    return artifact


async def list_workspace_artifacts(
    db: AnyDB,
    workspace_id: str,
    page: int = 1,
    page_size: int = 50,
    content_type: str | None = None,
) -> tuple[list[dict], int]:
    rows = [
        r for r in db.query(ARTIFACTS, "workspace_id", str(workspace_id))
        if not r.get("deleted_at")
        and (content_type is None or r.get("content_type") == content_type)
    ]
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    total = len(rows)
    start = (page - 1) * page_size
    return rows[start : start + page_size], total


async def update_artifact(
    db: AnyDB, artifact: dict, artifact_in: ArtifactUpdate, data: bytes | None = None
) -> dict:
    """Update artifact metadata. If data provided, creates new version."""
    update_data = artifact_in.model_dump(exclude_unset=True)
    update_data.pop("metadata", None)  # handled separately

    for field, value in update_data.items():
        artifact[field] = value
    artifact["content_type"] = infer_content_type(
        artifact.get("name"), artifact.get("content_type")
    )

    if artifact_in.metadata is not None:
        artifact["artifact_metadata"] = artifact_in.metadata

    if data:
        limit = artifact_max_size_bytes(db)
        if len(data) > limit:
            raise ArtifactError(
                f"Artifact exceeds the {limit // (1024 * 1024)} MB size limit set in Admin Settings.",
                status_code=400,
            )
        artifact["version"] = (artifact.get("version") or 1) + 1
        artifact["size_bytes"] = len(data)
        artifact["checksum"] = _compute_checksum(data)
        artifact["storage_path"] = _build_storage_path(
            artifact["workspace_id"], artifact["name"], artifact["version"]
        )
        storage_backend, storage = object_storage.get_object_storage(db)
        storage.upload_file(artifact["storage_path"], data, artifact.get("content_type"))
        artifact["storage_backend"] = storage_backend

    db.set(ARTIFACTS, artifact["id"], artifact)
    return artifact


async def read_artifact_bytes(db: AnyDB, artifact: dict) -> bytes | None:
    """Stored bytes for an artifact, or None when nothing was ever stored.

    Reads from the backend recorded on the artifact, falling back to the
    currently configured backend, so old files survive a backend switch.
    """
    key = object_storage.storage_key_for_artifact(artifact)
    backends = []
    recorded = (artifact.get("storage_backend") or "").strip()
    if recorded:
        backends.append(recorded)
    try:
        current, _ = object_storage.get_object_storage(db)
    except object_storage.StorageConfigError:
        current = None
    if current and current not in backends:
        backends.append(current)
    for name in backends:
        try:
            _, storage = object_storage.get_named_storage(name, db)
        except object_storage.StorageConfigError:
            continue
        data = storage.get_file(key)
        if data is not None:
            return data
    return None


async def artifact_download_url(db: AnyDB, artifact: dict) -> str | None:
    """A direct download URL when the backend provides one (S3 presigned
    URL); None for local files, which the API streams instead."""
    key = object_storage.storage_key_for_artifact(artifact)
    recorded = (artifact.get("storage_backend") or "").strip()
    try:
        _, storage = object_storage.get_named_storage(recorded or "local", db)
    except object_storage.StorageConfigError:
        return None
    try:
        return storage.download_url(key)
    except Exception:
        return None


async def delete_artifact(db: AnyDB, artifact: dict) -> None:
    artifact["deleted_at"] = now_iso()
    db.set(ARTIFACTS, artifact["id"], artifact)
