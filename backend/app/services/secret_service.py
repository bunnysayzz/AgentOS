"""Secrets Manager service - encrypted storage, CRUD (Firestore-backed)."""

import re

from cryptography.fernet import Fernet

from app.core.db import FirestoreDB, now_iso, stamp
from app.schemas.secret import SecretCreate, SecretUpdate

SECRETS = "secrets"


# ─── Encryption ────────────────────────────────────


def _get_fernet() -> Fernet:
    """Get a Fernet instance using the configured encryption key."""
    from app.services.key_provider import get_fernet as _provider_fernet

    return _provider_fernet("secret")


def encrypt_value(value: str) -> str:
    """Encrypt a secret value."""
    return _get_fernet().encrypt(value.encode()).decode()


def decrypt_value(encrypted: str) -> str:
    """Decrypt a secret value."""
    return _get_fernet().decrypt(encrypted.encode()).decode()


# ─── Errors ──────────────────────────────────────────


class SecretError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        self.message = message
        self.status_code = status_code
        super().__init__(self.message)


class SecretNotFoundError(SecretError):
    def __init__(self):
        super().__init__("Secret not found", status_code=404)


class SecretSlugTakenError(SecretError):
    def __init__(self):
        super().__init__("A secret with this slug already exists in this workspace", status_code=409)


# ─── CRUD ──────────────────────────────────────────


async def create_secret(db: FirestoreDB, workspace_id: str, secret_in: SecretCreate) -> dict:
    """Create a new secret (value is encrypted before storage)."""
    slug = secret_in.slug
    if slug is None:
        slug = secret_in.name.lower().replace(" ", "_").replace("-", "_")
        slug = "".join(c for c in slug if c.isalnum() or c == "_")
        if not slug:
            slug = "secret"

    for row in db.query(SECRETS, "workspace_id", str(workspace_id)):
        if row.get("slug") == slug and not row.get("deleted_at"):
            raise SecretSlugTakenError()

    encrypted = encrypt_value(secret_in.value)
    secret = stamp({
        "workspace_id": str(workspace_id),
        "name": secret_in.name,
        "slug": slug,
        "description": secret_in.description,
        "encrypted_value": encrypted,
        "provider": secret_in.provider.value,
        "environment": secret_in.environment,
        "is_active": True,
    })
    db.add(SECRETS, secret)
    return secret


async def get_secret_by_id(db: FirestoreDB, secret_id: str) -> dict | None:
    secret = db.get(SECRETS, str(secret_id))
    if secret is None or secret.get("deleted_at"):
        return None
    return secret


async def get_secret_value(db: FirestoreDB, secret_id: str) -> str | None:
    """Get a secret's decrypted value (for internal use by other services)."""
    secret = await get_secret_by_id(db, secret_id)
    if secret is None or not secret.get("encrypted_value"):
        return None
    try:
        return decrypt_value(secret["encrypted_value"])
    except Exception:
        return None


async def secret_exists(db: FirestoreDB, workspace_id: str, slug: str) -> bool:
    """True when a live (not deleted) secret with this slug exists.

    Bind-time validation (T16/G29) uses existence, not value lookup:
    a secret whose stored value cannot decrypt still counts as present,
    so a bind is refused only when the secret is really gone.
    """
    for row in db.query(SECRETS, "workspace_id", str(workspace_id)):
        if row.get("slug") == slug and not row.get("deleted_at"):
            return True
    return False


async def get_secret_value_by_slug(db: FirestoreDB, workspace_id: str, slug: str) -> str | None:
    """Decrypted value of a workspace secret by slug, or None when missing."""
    for row in db.query(SECRETS, "workspace_id", str(workspace_id)):
        if row.get("slug") == slug and not row.get("deleted_at"):
            if not row.get("encrypted_value"):
                return None
            try:
                return decrypt_value(row["encrypted_value"])
            except Exception:
                return None
    return None


# ─── Reference resolution (server-side only) ──────────

_SECRET_REF_RE = re.compile(r"\{\{\s*secrets\.([A-Za-z0-9_\-]+)\s*\}\}")


class SecretRefError(SecretError):
    """Raised when a {{secrets.NAME}} reference cannot be resolved."""

    def __init__(self, slug: str):
        super().__init__(
            f"Secret '{slug}' not found in this workspace. Add it on the "
            "Secrets page, or remove the reference.",
            status_code=400,
        )
        self.slug = slug


def find_secret_refs(text: str | None) -> list[str]:
    """Slugs referenced as {{secrets.NAME}} in a piece of stored text."""
    if not text:
        return []
    return _SECRET_REF_RE.findall(text)


async def resolve_secret_refs(db: FirestoreDB, workspace_id: str | None, text: str | None) -> str | None:
    """Replace {{secrets.NAME}} refs with decrypted values, server-side only.

    Runs at execution time: agent instructions, tool configs and MCP
    header values are stored with the placeholder intact, so the plaintext
    never reaches the frontend and never travels in an exported or cloned
    agent. An unknown slug fails loudly instead of silently sending the
    placeholder to a provider.
    """
    if not text or "{{secrets." not in text:
        return text
    if not workspace_id:
        match = _SECRET_REF_RE.search(text)
        raise SecretRefError(match.group(1) if match else "unknown")

    async def _replace(match: "re.Match[str]") -> str:
        slug = match.group(1)
        value = await get_secret_value_by_slug(db, str(workspace_id), slug)
        if value is None:
            raise SecretRefError(slug)
        return value

    # Resolve refs one at a time (each lookup is async).
    out = []
    last = 0
    for match in _SECRET_REF_RE.finditer(text):
        out.append(text[last:match.start()])
        out.append(await _replace(match))
        last = match.end()
    out.append(text[last:])
    return "".join(out)


async def resolve_secret_refs_in_dict(
    db: FirestoreDB, workspace_id: str | None, values: dict
) -> dict:
    """Resolve {{secrets.NAME}} refs in every string value of a dict."""
    resolved = {}
    for key, value in (values or {}).items():
        if isinstance(value, str):
            resolved[key] = await resolve_secret_refs(db, workspace_id, value)
        elif isinstance(value, dict):
            resolved[key] = await resolve_secret_refs_in_dict(db, workspace_id, value)
        else:
            resolved[key] = value
    return resolved


async def list_workspace_secrets(
    db: FirestoreDB, workspace_id: str, page: int = 1, page_size: int = 50
) -> tuple[list[dict], int]:
    rows = [r for r in db.query(SECRETS, "workspace_id", str(workspace_id)) if not r.get("deleted_at")]
    rows.sort(key=lambda r: r.get("name") or "")
    total = len(rows)
    start = (page - 1) * page_size
    return rows[start : start + page_size], total


async def update_secret(db: FirestoreDB, secret: dict, secret_in: SecretUpdate) -> dict:
    """Update a secret. If value is provided, it's re-encrypted."""
    update_data = secret_in.model_dump(exclude_unset=True)

    if "value" in update_data:
        secret["encrypted_value"] = encrypt_value(update_data.pop("value"))

    for field, value in update_data.items():
        secret[field] = value

    db.set(SECRETS, secret["id"], secret)
    return secret


async def delete_secret(db: FirestoreDB, secret: dict) -> None:
    secret["deleted_at"] = now_iso()
    secret["is_active"] = False
    db.set(SECRETS, secret["id"], secret)
