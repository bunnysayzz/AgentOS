"""Optional embeddings for workspace knowledge (#377).

Nothing here runs unless a workspace opts in. The opt-in is a
provider plus an embedding model, stored on the workspace settings
(``settings.knowledge_embedding``); the API key and base URL are
reused from the existing provider config for that provider
(workspace override first, instance config second), so there is no
second place to paste a key. As an instance-level alternative, a
provider config whose ``config`` dict carries ``embedding_model``
is picked up when the workspace has no setting of its own.

The wire call is the OpenAI-compatible ``POST {base_url}/embeddings``
that OpenAI, Mistral, OpenRouter, Together, vLLM and friends serve.
A provider without that endpoint fails with a plain error and
knowledge search falls back to keyword scoring; it never invents a
citation to cover the gap.

The public demo workspace never resolves an embedder: guest search
must not spend the operator's provider quota.
"""

from __future__ import annotations

import math
import re

from app.core.collections import (
    KNOWLEDGE_CHUNKS,
    PROVIDER_CONFIGS,
    WORKSPACE_PROVIDER_CONFIGS,
    WORKSPACES,
)
from app.core.db import AnyDB

EMBED_BATCH_SIZE = 64
EMBED_TIMEOUT_SECONDS = 30.0
# Cosine floor for a semantic-only hit to become a citation. Below
# this, near-random neighbours would pad the source list with chunks
# that do not cover the question.
MIN_SIMILARITY = 0.25

_PROVIDER_SLUG = re.compile(r"^[a-z0-9][a-z0-9_\-]{0,63}$")


class EmbeddingError(Exception):
    """Embedding provider failed; callers fall back to keyword."""


class ProviderEmbedder:
    """Sync embedder over one configured provider.

    ``embed(texts) -> list[list[float]]`` in input order. Tests
    inject a fake with the same two attributes (``model``, ``embed``)
    so no test ever calls a real provider.
    """

    def __init__(self, *, provider: str, model: str, base_url: str, api_key: str):
        self.provider = provider
        self.model = model
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key

    def embed(self, texts: list[str]) -> list[list[float]]:
        import httpx

        from app.services.ssrf_guard import SSRFBlockedError, pinned_target

        url = f"{self.base_url}/embeddings"
        try:
            # Pin at send time (#495): a check-then-post pair lets
            # DNS rebind between the guard and the connection, and
            # an env proxy would re-resolve around the pin.
            target = pinned_target(url)
        except SSRFBlockedError as exc:
            raise EmbeddingError(f"Embedding base URL blocked: {exc}") from None
        vectors: list[list[float]] = []
        for start in range(0, len(texts), EMBED_BATCH_SIZE):
            batch = texts[start : start + EMBED_BATCH_SIZE]
            try:
                with httpx.Client(
                    timeout=EMBED_TIMEOUT_SECONDS, trust_env=False
                ) as client:
                    resp = client.post(
                        target.url,
                        json={"model": self.model, "input": batch},
                        headers={
                            "Authorization": f"Bearer {self._api_key}",
                            **target.headers,
                        },
                        extensions=target.extensions or None,
                    )
            except httpx.HTTPError as exc:
                raise EmbeddingError(
                    f"Embedding provider {self.provider} unreachable: {exc}"
                ) from None
            if resp.status_code != 200:
                raise EmbeddingError(
                    f"Embedding provider {self.provider} returned "
                    f"{resp.status_code} for model {self.model}. Check the "
                    "model name and that the provider serves /embeddings."
                )
            try:
                data = resp.json()["data"]
                ordered = sorted(data, key=lambda item: item.get("index", 0))
                batch_vectors = [
                    [float(v) for v in item["embedding"]] for item in ordered
                ]
            except (ValueError, KeyError, TypeError) as exc:
                raise EmbeddingError(
                    f"Embedding provider {self.provider} returned an "
                    f"unreadable response: {exc}"
                ) from None
            if len(batch_vectors) != len(batch) or any(
                not vec for vec in batch_vectors
            ):
                raise EmbeddingError(
                    f"Embedding provider {self.provider} returned "
                    f"{len(batch_vectors)} vectors for {len(batch)} inputs."
                )
            vectors.extend(batch_vectors)
        return vectors


def cosine(a: list[float], b: list[float]) -> float:
    """Cosine similarity; 0.0 for mismatched or zero vectors."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if not norm_a or not norm_b:
        return 0.0
    return dot / (norm_a * norm_b)


def _workspace(db: AnyDB, workspace_id: str) -> dict | None:
    return db.get(WORKSPACES, str(workspace_id))


def workspace_embedding_setting(db: AnyDB, workspace_id: str) -> dict | None:
    ws = _workspace(db, workspace_id)
    if not ws:
        return None
    setting = (ws.get("settings") or {}).get("knowledge_embedding")
    if not isinstance(setting, dict):
        return None
    provider = str(setting.get("provider") or "").strip()
    model = str(setting.get("model") or "").strip()
    if not provider or not model:
        return None
    return {"provider": provider, "model": model}


def _provider_row(db: AnyDB, workspace_id: str, provider: str) -> dict | None:
    """Workspace override first, then the instance config."""
    row = db.get(
        WORKSPACE_PROVIDER_CONFIGS, f"{workspace_id}:{provider}"
    )
    if row and row.get("encrypted_api_key"):
        return row
    row = db.get(PROVIDER_CONFIGS, provider)
    if row and row.get("encrypted_api_key"):
        return row
    return None


def _embedder_for(db: AnyDB, workspace_id: str, provider: str, model: str):
    row = _provider_row(db, workspace_id, provider)
    if row is None:
        return None
    base_url = str(row.get("base_url") or "").strip()
    if not base_url:
        from app.services.provider_metadata import get_provider_metadata

        base_url = str(get_provider_metadata(provider).get("base_url") or "")
    if not base_url:
        return None
    from app.services.provider_service import decrypt_provider_key

    try:
        api_key = decrypt_provider_key(str(row["encrypted_api_key"]))
    except Exception:
        return None
    if not api_key:
        return None
    return ProviderEmbedder(
        provider=provider, model=model, base_url=base_url, api_key=api_key
    )


def resolve_embedder(db: AnyDB, workspace_id: str) -> ProviderEmbedder | None:
    """The workspace's embedder, or None for keyword-only.

    None is the normal state: no opt-in, demo workspace, or the
    chosen provider has no usable key/base URL. Callers treat None
    as "keyword search, unchanged".
    """
    ws = _workspace(db, workspace_id)
    if ws is not None and ws.get("is_demo"):
        return None
    setting = workspace_embedding_setting(db, workspace_id)
    if setting:
        return _embedder_for(
            db, str(workspace_id), setting["provider"], setting["model"]
        )
    # Instance/workspace provider config carrying config.embedding_model.
    for collection, field in (
        (WORKSPACE_PROVIDER_CONFIGS, "workspace_id"),
        (PROVIDER_CONFIGS, None),
    ):
        rows = (
            db.query(collection, field, str(workspace_id))
            if field
            else db.query(collection)
        )
        for row in rows:
            config = row.get("config") or {}
            model = str(config.get("embedding_model") or "").strip()
            provider = str(row.get("provider") or "").strip()
            if model and provider and row.get("encrypted_api_key"):
                embedder = _embedder_for(db, str(workspace_id), provider, model)
                if embedder is not None:
                    return embedder
    return None


def available_providers(db: AnyDB, workspace_id: str) -> list[str]:
    """Provider slugs with a stored key this workspace could embed with."""
    slugs = set()
    for row in db.query(
        WORKSPACE_PROVIDER_CONFIGS, "workspace_id", str(workspace_id)
    ):
        if row.get("encrypted_api_key") and row.get("provider"):
            slugs.add(str(row["provider"]))
    for row in db.query(PROVIDER_CONFIGS):
        if row.get("encrypted_api_key") and row.get("provider"):
            slugs.add(str(row["provider"]))
    return sorted(slugs)


def embedding_status(db: AnyDB, workspace_id: str) -> dict:
    """What the Knowledge page shows: opt-in state plus chunk coverage."""
    setting = workspace_embedding_setting(db, workspace_id)
    embedder = resolve_embedder(db, workspace_id)
    chunks = [
        r
        for r in db.query(KNOWLEDGE_CHUNKS, "workspace_id", str(workspace_id))
        if not r.get("deleted_at") and r.get("text")
    ]
    model = getattr(embedder, "model", None) or (setting or {}).get("model")
    embedded = sum(
        1
        for r in chunks
        if r.get("embedding") and r.get("embedding_model") == model
    )
    provider = getattr(embedder, "provider", None) or (setting or {}).get(
        "provider"
    )
    available = available_providers(db, workspace_id)
    provider_available = bool(provider) and provider in available
    # The configured provider always appears in the option list, even
    # when its key was removed: otherwise the Knowledge page select
    # rendered blank/disabled while the status named a provider, and
    # the mismatch read as a broken page. provider_available plus
    # warning say plainly that keyword search is carrying the load.
    if provider and provider not in available:
        available = sorted([*available, provider])
    warning = None
    if provider and not provider_available:
        warning = (
            f"No API key is configured for provider '{provider}', so "
            "semantic search is off and keyword search is used. Add "
            "the key on the Providers page or pick another provider."
        )
    return {
        "configured": embedder is not None,
        "provider": provider,
        "model": model,
        "available_providers": available,
        "provider_available": provider_available,
        "warning": warning,
        "embedded_chunks": embedded,
        "total_chunks": len(chunks),
    }


def set_embedding_config(
    db: AnyDB, workspace_id: str, provider: str | None, model: str | None
) -> dict:
    """Store or clear the workspace opt-in. Raises ValueError on bad input."""
    ws = _workspace(db, workspace_id)
    if ws is None:
        raise ValueError("Workspace not found")
    settings = dict(ws.get("settings") or {})
    provider = str(provider or "").strip().lower()
    model = str(model or "").strip()
    if not provider and not model:
        settings.pop("knowledge_embedding", None)
        ws["settings"] = settings
        db.set(WORKSPACES, str(workspace_id), ws)
        return embedding_status(db, workspace_id)
    if not _PROVIDER_SLUG.match(provider):
        raise ValueError("Provider name is not valid")
    if not model or len(model) > 200:
        raise ValueError("Embedding model is required (200 chars max)")
    if _provider_row(db, str(workspace_id), provider) is None:
        raise ValueError(
            f"No API key is configured for provider '{provider}'. "
            "Add it on the Providers page first; embeddings reuse that key."
        )
    settings["knowledge_embedding"] = {"provider": provider, "model": model}
    ws["settings"] = settings
    db.set(WORKSPACES, str(workspace_id), ws)
    return embedding_status(db, workspace_id)
