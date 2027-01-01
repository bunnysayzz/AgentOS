"""Object storage abstraction: local disk or any S3-compatible bucket.

AgentOS kept artifact files nowhere: artifacts stored only metadata in the
database, and the "content" a user previewed or downloaded was text pasted
into ``artifact_metadata.content``. This module gives artifact bytes a real
home, behind one small interface, following the pattern Dify, Open WebUI,
AppFlowy and Nextcloud converge on:

- ``STORAGE_PROVIDER`` picks ``local`` (default) or ``s3``.
- S3 fields are the Open WebUI set: ``S3_ENDPOINT_URL``,
  ``S3_BUCKET_NAME``, ``S3_REGION_NAME``, ``S3_ACCESS_KEY_ID``,
  ``S3_SECRET_ACCESS_KEY``, ``S3_ADDRESSING_STYLE`` (``auto``/``path``/
  ``virtual``), ``S3_KEY_PREFIX``. Any S3-compatible service works: AWS S3,
  MinIO, Cloudflare R2, Backblaze B2, Wasabi, DigitalOcean Spaces, GCS
  S3-interop. The bucket must already exist; AgentOS never auto-creates
  it (Dify and Open WebUI do the same).
- Config precedence is the same as deployment settings
  (``app/core/deployment.py``): env > ``agentos.config.yaml`` > Admin UI
  saved value > default. Credentials are secrets: env wins, otherwise the
  Admin UI value is stored Fernet-encrypted with the same scheme provider
  keys use, and the secret is never returned to any client.
- Switching backends never migrates data: files written under one backend
  stay there. ``scripts/migrate_storage.py`` copies local files into the
  bucket for operators who want to move.

Local backend root is ``ARTIFACT_STORAGE_PATH`` (``./data/artifacts`` by
default). S3 object keys reuse the artifact storage path
(``workspaces/<id>/artifacts/<name>/v<n>``), optionally under a prefix.
"""

import hashlib
import logging
import os
from pathlib import Path
from typing import Any, Protocol

from app.core import deployment
from app.core.config import settings
from app.services.provider_service import _decrypt_key, _encrypt_key

logger = logging.getLogger(__name__)

# ─── Setting keys ────────────────────────────────────────────────────

# Non-secret fields, as stored in the deployment_settings/deployment doc
# and accepted in agentos.config.yaml.
PROVIDER_KEY = "storage_provider"
ENDPOINT_KEY = "s3_endpoint_url"
BUCKET_KEY = "s3_bucket_name"
REGION_KEY = "s3_region_name"
ACCESS_KEY_ID_KEY = "s3_access_key_id"
ADDRESSING_KEY = "s3_addressing_style"
PREFIX_KEY = "s3_key_prefix"
# Encrypted secret, deployment doc only (never in the config file schema
# an operator is expected to edit, never returned to the frontend).
SECRET_DOC_KEY = "storage_s3_secret_encrypted"

VALID_PROVIDERS = ("local", "s3")
VALID_ADDRESSING = ("auto", "path", "virtual")

DEFAULT_KEY_PREFIX = "agentos/"

# Env var for each non-secret field.
ENV_FOR_KEY = {
    PROVIDER_KEY: "STORAGE_PROVIDER",
    ENDPOINT_KEY: "S3_ENDPOINT_URL",
    BUCKET_KEY: "S3_BUCKET_NAME",
    REGION_KEY: "S3_REGION_NAME",
    ACCESS_KEY_ID_KEY: "S3_ACCESS_KEY_ID",
    ADDRESSING_KEY: "S3_ADDRESSING_STYLE",
    PREFIX_KEY: "S3_KEY_PREFIX",
}

# Config-file keys accepted in agentos.config.yaml (same names as the doc).
FILE_KEYS = (
    PROVIDER_KEY,
    ENDPOINT_KEY,
    BUCKET_KEY,
    REGION_KEY,
    ACCESS_KEY_ID_KEY,
    ADDRESSING_KEY,
    PREFIX_KEY,
    "s3_secret_access_key",
)

DEFAULTS: dict[str, Any] = {
    PROVIDER_KEY: "local",
    ENDPOINT_KEY: "",
    BUCKET_KEY: "",
    REGION_KEY: "us-east-1",
    ACCESS_KEY_ID_KEY: "",
    ADDRESSING_KEY: "auto",
    PREFIX_KEY: DEFAULT_KEY_PREFIX,
}

# Upload cap (MB) when no artifact_max_size_mb is stored. The settings
# worker owns enforcing that setting elsewhere; uploads need a cap even
# before it lands, so the stored value is honoured when present.
DEFAULT_MAX_UPLOAD_MB = 25


# ─── Resolution (env > file > saved > default) ───────────────────────


def _file_values() -> dict[str, Any]:
    """Storage keys from agentos.config.yaml (operator-managed file)."""
    path = deployment._config_file_path()
    if path is None:
        return {}
    try:
        import yaml

        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            return {}
        return {k: v for k, v in raw.items() if k in FILE_KEYS}
    except Exception as e:
        logger.warning(f"Ignoring storage keys in config file {path}: {e}")
        return {}


def _stored_doc(db) -> dict[str, Any]:
    if db is None:
        return {}
    try:
        doc = db.get(deployment.DEPLOYMENT_SETTINGS, deployment.DEPLOYMENT_DOC_ID)
    except Exception as e:
        logger.warning(f"Storage settings read skipped: {e}")
        return {}
    return dict(doc) if doc else {}


def _env_value(key: str) -> Any:
    attr = ENV_FOR_KEY.get(key)
    if not attr:
        return None
    value = getattr(settings, attr, None)
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    return value


def resolve_storage_settings(db=None) -> dict[str, Any]:
    """Resolve every storage setting with its source.

    Returns a dict with the resolved values plus ``sources`` (per-field
    ``env``/``file``/``saved``/``default``), ``locked`` (per-field True when
    env or file wins, so the Admin UI shows it read-only) and
    ``secret_configured`` (True when an S3 secret is available from env or
    from the encrypted stored value). The secret value itself is never in
    this dict; use :func:`resolve_storage_secret` for it.
    """
    file_values = _file_values()
    stored = _stored_doc(db) if settings.AGENTOS_ENABLE_PERSISTENT_CONFIG else {}
    out: dict[str, Any] = {}
    sources: dict[str, str] = {}
    locked: dict[str, bool] = {}
    for key, default in DEFAULTS.items():
        env_value = _env_value(key)
        if env_value is not None:
            out[key] = env_value
            sources[key] = "env"
        elif key in file_values:
            out[key] = file_values[key]
            sources[key] = "file"
        elif key in stored:
            out[key] = stored[key]
            sources[key] = "saved"
        else:
            out[key] = default
            sources[key] = "default"
        locked[key] = sources[key] in ("env", "file")
    provider = str(out[PROVIDER_KEY]).strip().lower()
    # Kept as-is when unknown: the factory raises RuntimeError on it
    # instead of silently falling back to local (Open WebUI rule).
    out[PROVIDER_KEY] = provider or "local"
    addressing = str(out[ADDRESSING_KEY]).strip().lower()
    out[ADDRESSING_KEY] = addressing if addressing in VALID_ADDRESSING else "auto"
    out["sources"] = sources
    out["locked"] = locked
    secret = _resolve_secret(db, file_values, stored)
    out["secret_configured"] = secret is not None
    if (settings.S3_SECRET_ACCESS_KEY or "").strip():
        out["secret_source"] = "env"
    elif str(file_values.get("s3_secret_access_key") or "").strip():
        out["secret_source"] = "file"
    elif str(stored.get(SECRET_DOC_KEY) or "").strip():
        out["secret_source"] = "saved"
    else:
        out["secret_source"] = "none"
    return out


def _resolve_secret(db, file_values: dict, stored: dict) -> str | None:
    """The S3 secret, or None. Env wins, then config file, then the stored
    encrypted value. The value is only ever used server-side."""
    env_secret = (settings.S3_SECRET_ACCESS_KEY or "").strip()
    if env_secret:
        return env_secret
    file_secret = str(file_values.get("s3_secret_access_key") or "").strip()
    if file_secret:
        return file_secret
    encrypted = str(stored.get(SECRET_DOC_KEY) or "").strip()
    if not encrypted:
        return None
    try:
        return _decrypt_key(encrypted)
    except Exception as e:
        logger.warning(f"Stored S3 secret could not be decrypted: {e}")
        return None


def resolve_storage_secret(db=None) -> str | None:
    """The S3 secret key, or None when none is configured anywhere."""
    file_values = _file_values()
    stored = _stored_doc(db) if settings.AGENTOS_ENABLE_PERSISTENT_CONFIG else {}
    return _resolve_secret(db, file_values, stored)


def max_upload_bytes(db=None) -> int:
    """Upload cap in bytes (stored artifact_max_size_mb, else default)."""
    stored = _stored_doc(db) if settings.AGENTOS_ENABLE_PERSISTENT_CONFIG else {}
    try:
        mb = int(stored.get("artifact_max_size_mb") or DEFAULT_MAX_UPLOAD_MB)
    except (TypeError, ValueError):
        mb = DEFAULT_MAX_UPLOAD_MB
    return max(1, mb) * 1024 * 1024


# ─── Backends ────────────────────────────────────────────────────────


class ObjectStorage(Protocol):
    """Minimal object store. Method names copy Open WebUI's abstract
    StorageProvider (get_file / upload_file / delete_file) so anyone who
    has read that code recognises this one; ``exists`` and
    ``download_url`` are AgentOS additions (a presigned URL for S3,
    None for local files, which the API streams instead)."""

    name: str

    def upload_file(self, key: str, data: bytes, content_type: str | None = None) -> str:
        """Store bytes under key; returns the stored key."""
        ...

    def get_file(self, key: str) -> bytes | None:
        """Stored bytes, or None when the key is missing."""
        ...

    def delete_file(self, key: str) -> None:
        ...

    def exists(self, key: str) -> bool:
        ...

    def download_url(self, key: str, expires_in: int = 300) -> str | None:
        """A URL the browser can download from, or None when the backend
        has no direct-download URL (local files are streamed by the API).
        Default expiry is 300s, Dify's FILES_ACCESS_TIMEOUT."""
        ...


def _safe_key(key: str) -> str:
    """Reject traversal outside the storage root."""
    parts = [p for p in key.replace("\\", "/").split("/") if p not in ("", ".")]
    if ".." in parts:
        raise ValueError("Invalid storage key")
    return "/".join(parts)


class LocalObjectStorage:
    """Files under ARTIFACT_STORAGE_PATH. The default backend."""

    name = "local"

    def __init__(self, root: str | None = None):
        self.root = Path(root or settings.ARTIFACT_STORAGE_PATH)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        root = os.path.realpath(self.root)
        path = os.path.realpath(os.path.join(root, _safe_key(key)))
        if path != root and not path.startswith(root + os.sep):
            raise ValueError("Invalid storage key")
        return Path(path)

    def upload_file(self, key: str, data: bytes, content_type: str | None = None) -> str:
        # Inline root check, same rule as _path: the resolved path
        # must stay inside the storage root or the write is refused.
        root = os.path.realpath(self.root)
        resolved = os.path.realpath(os.path.join(root, _safe_key(key)))
        if resolved != root and not resolved.startswith(root + os.sep):
            raise ValueError("Invalid storage key")
        path = Path(resolved)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return key

    def get_file(self, key: str) -> bytes | None:
        path = self._path(key)
        return path.read_bytes() if path.is_file() else None

    def delete_file(self, key: str) -> None:
        path = self._path(key)
        if path.is_file():
            path.unlink()

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def download_url(self, key: str, expires_in: int = 300) -> str | None:
        return None

    def list_keys(self, prefix: str = "") -> list[str]:
        """All stored keys under prefix (used by the migrate script)."""
        base = self.root / _safe_key(prefix) if prefix else self.root
        if not base.exists():
            return []
        return sorted(
            str(p.relative_to(self.root)).replace(os.sep, "/")
            for p in base.rglob("*")
            if p.is_file()
        )


class S3ObjectStorage:
    """Any S3-compatible bucket (AWS S3, MinIO, R2, B2, Wasabi, Spaces,
    GCS S3-interop). The bucket must already exist."""

    name = "s3"

    def __init__(self, client, bucket: str, prefix: str = ""):
        self._client = client
        self.bucket = bucket
        self.prefix = (prefix or "").strip("/")

    def _object_key(self, key: str) -> str:
        safe = _safe_key(key)
        return f"{self.prefix}/{safe}" if self.prefix else safe

    def upload_file(self, key: str, data: bytes, content_type: str | None = None) -> str:
        kwargs: dict[str, Any] = {"Bucket": self.bucket, "Key": self._object_key(key), "Body": data}
        if content_type:
            kwargs["ContentType"] = content_type
        self._client.put_object(**kwargs)
        return key

    def get_file(self, key: str) -> bytes | None:
        try:
            resp = self._client.get_object(Bucket=self.bucket, Key=self._object_key(key))
        except Exception as e:
            if "NoSuchKey" in str(e) or "404" in str(e):
                return None
            raise
        body = resp.get("Body")
        return body.read() if body is not None else None

    def delete_file(self, key: str) -> None:
        self._client.delete_object(Bucket=self.bucket, Key=self._object_key(key))

    def exists(self, key: str) -> bool:
        try:
            self._client.head_object(Bucket=self.bucket, Key=self._object_key(key))
            return True
        except Exception:
            return False

    def list_keys(self, prefix: str = "") -> list[str]:
        """All object keys under prefix (offsite backup retention)."""
        full_prefix = self._object_key(prefix) if prefix else self.prefix
        keys: list[str] = []
        token = None
        while True:
            kwargs: dict[str, Any] = {"Bucket": self.bucket, "Prefix": full_prefix}
            if token:
                kwargs["ContinuationToken"] = token
            resp = self._client.list_objects_v2(**kwargs)
            for item in resp.get("Contents") or []:
                key = item.get("Key") or ""
                if self.prefix and key.startswith(self.prefix + "/"):
                    key = key[len(self.prefix) + 1:]
                keys.append(key)
            if not resp.get("IsTruncated"):
                break
            token = resp.get("NextContinuationToken")
        return sorted(keys)

    def download_url(self, key: str, expires_in: int = 300) -> str | None:
        return self._client.generate_presigned_url(
            "get_object",
            Params={"Bucket": self.bucket, "Key": self._object_key(key)},
            ExpiresIn=expires_in,
        )


class StorageConfigError(RuntimeError):
    """The storage backend is configured but unusable (missing bucket, bad
    credentials, unreachable endpoint). A RuntimeError, like Open WebUI's
    factory: a bad storage config fails loud instead of silently falling
    back to local disk."""


def build_s3_client(resolved: dict[str, Any], secret: str | None):
    """A boto3 S3 client for the resolved settings (lazy import so local
    installs never need boto3)."""
    import boto3
    from botocore.config import Config

    addressing = resolved.get(ADDRESSING_KEY)
    s3_config = Config(
        **({"s3": {"addressing_style": addressing}} if addressing in ("path", "virtual") else {}),
        connect_timeout=10,
        read_timeout=30,
        retries={"max_attempts": 2},
    )
    kwargs: dict[str, Any] = {
        "service_name": "s3",
        "region_name": resolved.get(REGION_KEY) or "us-east-1",
        "config": s3_config,
    }
    endpoint = (resolved.get(ENDPOINT_KEY) or "").strip()
    if endpoint:
        kwargs["endpoint_url"] = endpoint
    access_key = (resolved.get(ACCESS_KEY_ID_KEY) or "").strip()
    if access_key:
        kwargs["aws_access_key_id"] = access_key
    if secret:
        kwargs["aws_secret_access_key"] = secret
    return boto3.client(**kwargs)


def get_storage_provider(db=None) -> tuple[str, ObjectStorage]:
    """The configured backend: (``local``|``s3``, storage instance).

    Open WebUI's factory pattern: an unknown provider type raises
    RuntimeError instead of silently falling back, so a typo in
    STORAGE_PROVIDER breaks loudly at the call site instead of writing
    files somewhere the operator never intended.
    """
    resolved = resolve_storage_settings(db)
    provider = resolved[PROVIDER_KEY]
    if provider not in VALID_PROVIDERS:
        raise RuntimeError(f"Unknown storage provider type: {provider}")
    return provider, _build_storage(provider, resolved, db)


def get_object_storage(db=None) -> tuple[str, ObjectStorage]:
    """Same as :func:`get_storage_provider` (older name, kept for callers)."""
    return get_storage_provider(db)


def get_named_storage(name: str, db=None) -> tuple[str, ObjectStorage]:
    """A specific backend by name, using the resolved S3 settings. Reads
    use this: an artifact records the backend its bytes live on, so
    switching the configured backend never orphans old files."""
    resolved = resolve_storage_settings(db)
    if name not in VALID_PROVIDERS:
        raise RuntimeError(f"Unknown storage provider type: {name}")
    return name, _build_storage(name, resolved, db)


def _build_storage(provider: str, resolved: dict[str, Any], db=None) -> ObjectStorage:
    if provider == "s3":
        bucket = (resolved.get(BUCKET_KEY) or "").strip()
        if not bucket:
            raise StorageConfigError("S3 storage is selected but no bucket is configured.")
        secret = _resolve_secret(db, _file_values(), _stored_doc(db))
        if not secret and not (resolved.get(ACCESS_KEY_ID_KEY) or "").strip():
            # No static keys at all: boto3 falls back to the default AWS
            # credential chain (IAM role), which is the supported path for
            # EC2/ECS-hosted installs.
            logger.info("S3 storage without static keys: using the AWS credential chain.")
        client = build_s3_client(resolved, secret)
        return S3ObjectStorage(client, bucket, str(resolved.get(PREFIX_KEY) or ""))
    return LocalObjectStorage()


def test_storage_connection(db=None) -> dict[str, Any]:
    """Check the configured backend end to end: write a probe object, read
    it back, delete it. Returns ``{ok, backend, detail}``. Never raises
    for a backend failure; the detail is what the Admin UI shows."""
    try:
        resolved = resolve_storage_settings(db)
        provider = resolved[PROVIDER_KEY]
        if provider not in VALID_PROVIDERS:
            return {"ok": False, "backend": provider, "detail": f"Unknown storage provider type: {provider}"}
        if provider == "s3":
            bucket = (resolved.get(BUCKET_KEY) or "").strip()
            if not bucket:
                return {"ok": False, "backend": "s3", "detail": "No bucket configured."}
            secret = resolve_storage_secret(db)
            client = build_s3_client(resolved, secret)
            try:
                client.head_bucket(Bucket=bucket)
            except Exception as e:
                return {"ok": False, "backend": "s3", "detail": f"Bucket not reachable: {e}"}
            probe = f"{(resolved.get(PREFIX_KEY) or '').strip('/')}/__agentos_probe__"
            probe = probe.lstrip("/")
            try:
                client.put_object(Bucket=bucket, Key=probe, Body=b"agentos-storage-probe")
                client.get_object(Bucket=bucket, Key=probe)
            except Exception as e:
                return {"ok": False, "backend": "s3", "detail": f"Bucket write/read failed: {e}"}
            finally:
                try:
                    client.delete_object(Bucket=bucket, Key=probe)
                except Exception:
                    pass
            return {"ok": True, "backend": "s3", "detail": f"Bucket '{bucket}' is reachable and writable."}
        storage = LocalObjectStorage()
        probe = "__agentos_probe__"
        storage.upload_file(probe, b"agentos-storage-probe")
        ok = storage.get_file(probe) == b"agentos-storage-probe"
        storage.delete_file(probe)
        return {"ok": ok, "backend": "local", "detail": f"Local storage at {storage.root} is writable." if ok else "Local storage probe failed."}
    except StorageConfigError as e:
        return {"ok": False, "backend": "local", "detail": str(e)}
    except Exception as e:
        return {"ok": False, "backend": "unknown", "detail": f"Storage check failed: {e}"}


def save_storage_settings(db, updates: dict[str, Any]) -> dict[str, Any]:
    """Persist admin-chosen storage settings (non-secret fields only, plus
    an optional new secret, stored encrypted). Env- or file-locked fields
    are refused. Returns the public (redacted) view."""
    if not settings.AGENTOS_ENABLE_PERSISTENT_CONFIG:
        raise ValueError(
            "Persistent config is disabled (AGENTOS_ENABLE_PERSISTENT_CONFIG=false): "
            "env vars are authoritative and Admin UI edits are NOT saved."
        )
    resolved = resolve_storage_settings(db)
    locked = [k for k in updates if k in resolved["locked"] and resolved["locked"][k]]
    if locked:
        raise ValueError(
            "These settings are locked by env var or config file, unset it there first: "
            + ", ".join(sorted(locked))
        )
    known = {k: v for k, v in updates.items() if k in DEFAULTS}
    if PROVIDER_KEY in known:
        provider = str(known[PROVIDER_KEY]).strip().lower()
        if provider not in VALID_PROVIDERS:
            raise ValueError("storage_provider must be 'local' or 's3'.")
    if ADDRESSING_KEY in known:
        addressing = str(known[ADDRESSING_KEY]).strip().lower()
        if addressing not in VALID_ADDRESSING:
            raise ValueError("s3_addressing_style must be 'auto', 'path' or 'virtual'.")
    if updates.get("secret"):
        known[SECRET_DOC_KEY] = _encrypt_key(str(updates["secret"]))
    doc = _stored_doc(db)
    doc.update(known)
    from app.core.db import now_iso

    doc["updated_at"] = now_iso()
    db.set(deployment.DEPLOYMENT_SETTINGS, deployment.DEPLOYMENT_DOC_ID, doc)
    return public_storage_settings(db)


def public_storage_settings(db=None) -> dict[str, Any]:
    """The Admin UI view: resolved values, sources, locked flags, and
    whether a secret is configured. The secret value is never included."""
    resolved = resolve_storage_settings(db)
    return {
        "provider": resolved[PROVIDER_KEY],
        "endpoint_url": resolved[ENDPOINT_KEY],
        "bucket": resolved[BUCKET_KEY],
        "region": resolved[REGION_KEY],
        "access_key_id": resolved[ACCESS_KEY_ID_KEY],
        "addressing_style": resolved[ADDRESSING_KEY],
        "key_prefix": resolved[PREFIX_KEY],
        "secret_configured": resolved["secret_configured"],
        "secret_source": resolved.get("secret_source", "none"),
        "sources": resolved["sources"],
        "locked": resolved["locked"],
    }


def storage_key_for_artifact(artifact: dict) -> str:
    """The object key for an artifact (its stored storage_path, or the
    deterministic path for its current version)."""
    stored = (artifact.get("storage_path") or "").strip()
    if stored.startswith(("s3://", "local://")):
        return stored.split("://", 1)[1]
    if stored:
        return stored
    # Fallback for rows with no stored path: key off the artifact
    # id (a UUID), never the display name.
    return (
        f"workspaces/{artifact.get('workspace_id')}/artifacts/"
        f"{artifact.get('id')}/v{artifact.get('version') or 1}"
    )


def checksum(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
