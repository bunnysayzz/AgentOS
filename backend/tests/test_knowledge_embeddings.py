"""#377 knowledge embeddings: semantic retrieval over cited chunks.

A fake embedder maps concepts to axes (money-back, shipping,
password) so a paraphrased query shares no keywords with the chunk
it should cite. No network, no real provider keys: the wire-format
test stubs the httpx client and the SSRF pin.
"""

import httpx
import pytest

from app.core.collections import KNOWLEDGE_CHUNKS, PROVIDER_CONFIGS, WORKSPACES
from app.core.db import stamp
from app.services import embedding_service, knowledge_service, provider_service
from app.services.embedding_service import EmbeddingError, ProviderEmbedder

DOC = (
    "# Refund policy\n\n"
    "Refunds are issued within 14 days of approval.\n\n"
    "# Shipping\n\n"
    "Orders ship in two business days by courier.\n"
)

_CONCEPTS = [
    ("refund", "money", "reimburse", "payback", "chargeback"),
    ("ship", "courier", "delivery", "parcel"),
    ("password", "login", "sign-in", "credential"),
]


class FakeEmbedder:
    """Concept-axis embedder: paraphrases land on the same axis."""

    def __init__(self, model="fake-embed-1"):
        self.model = model
        self.calls = []

    def embed(self, texts):
        self.calls.append(list(texts))
        vectors = []
        for text in texts:
            lowered = text.lower()
            vec = [
                float(any(word in lowered for word in concept))
                for concept in _CONCEPTS
            ]
            vectors.append(vec if any(vec) else [0.0, 0.0, 0.0])
        return vectors


class BrokenEmbedder:
    model = "fake-embed-1"

    def embed(self, texts):
        raise EmbeddingError("provider down (fake)")


def _ingest(db, ws="ws-1", embedder=None, resolve=False):
    return knowledge_service.ingest(
        db, ws, "policy.md", DOC,
        user_id="u1", embedder=embedder, resolve_embeddings=resolve,
    )


# ─── No provider: keyword path unchanged ──────────────────────────


async def test_no_provider_keyword_unchanged_and_keyword_miss_is_empty(db_session):
    _ingest(db_session)
    found = knowledge_service.search(
        db_session, "ws-1", "refund days", resolve_embeddings=False
    )
    assert set(found) == {"query", "citations", "sufficient"}
    assert found["sufficient"] is True
    assert found["citations"][0]["n"] == 1
    assert "14 days" in found["citations"][0]["excerpt"]
    assert "match" not in found["citations"][0]

    # Paraphrase with no shared keywords: keyword search misses,
    # and says so instead of fabricating a citation.
    missed = knowledge_service.search(
        db_session, "ws-1", "money back please",
        resolve_embeddings=False,
    )
    assert missed == {
        "query": "money back please",
        "citations": [],
        "sufficient": False,
    }


# ─── Semantic: paraphrase finds the chunk, numbered ───────────────


async def test_semantic_finds_keyword_miss_with_numbered_citation(db_session):
    fake = FakeEmbedder()
    doc = _ingest(db_session, embedder=fake)
    assert doc["embedding_model"] == "fake-embed-1"
    assert doc["embedded_chunk_count"] == doc["chunk_count"]

    found = knowledge_service.search(
        db_session, "ws-1", "money back please", embedder=fake
    )
    assert found["sufficient"] is True
    assert found["retrieval"] in ("semantic", "hybrid")
    top = found["citations"][0]
    assert top["n"] == 1
    assert top["document_name"] == "policy.md"
    assert "14 days" in top["excerpt"]
    assert top["match"] == "semantic"
    assert top["similarity"] > 0.9
    # Citation numbers are sequential from 1.
    assert [c["n"] for c in found["citations"]] == list(
        range(1, len(found["citations"]) + 1)
    )
    # The injected context uses the same numbers.
    context = knowledge_service.citation_context(found["citations"])
    assert "[1] policy.md" in context


async def test_below_similarity_floor_no_fabricated_citation(db_session):
    fake = FakeEmbedder()
    _ingest(db_session, embedder=fake)
    # Password concept is absent from the document.
    found = knowledge_service.search(
        db_session, "ws-1", "reset my password login", embedder=fake
    )
    assert found["citations"] == []
    assert found["sufficient"] is False


async def test_hybrid_keyword_and_semantic_merge(db_session):
    fake = FakeEmbedder()
    _ingest(db_session, embedder=fake)
    found = knowledge_service.search(
        db_session, "ws-1", "refund money back", embedder=fake
    )
    assert found["retrieval"] == "hybrid"
    assert found["citations"][0]["match"] == "hybrid"
    assert "14 days" in found["citations"][0]["excerpt"]


async def test_semantic_workspace_isolation(db_session):
    fake = FakeEmbedder()
    _ingest(db_session, ws="ws-1", embedder=fake)
    found = knowledge_service.search(
        db_session, "ws-2", "money back please", embedder=fake
    )
    assert found["citations"] == []
    assert found["sufficient"] is False


# ─── Failures fall back, never lose the document ──────────────────


async def test_search_embedding_failure_falls_back_to_keyword(db_session):
    _ingest(db_session, embedder=FakeEmbedder())
    found = knowledge_service.search(
        db_session, "ws-1", "refund days", embedder=BrokenEmbedder()
    )
    assert found["sufficient"] is True
    assert "14 days" in found["citations"][0]["excerpt"]
    assert found["retrieval"] == "keyword"
    assert "provider down" in found["embedding_error"]


async def test_ingest_embedding_failure_stores_keyword_only_then_reindex(db_session):
    doc = _ingest(db_session, embedder=BrokenEmbedder())
    assert doc["embedded_chunk_count"] == 0
    assert any("Embedding failed" in w for w in doc["warnings"])
    # Keyword search still works on the stored document.
    found = knowledge_service.search(
        db_session, "ws-1", "refund", resolve_embeddings=False
    )
    assert found["sufficient"] is True

    fake = FakeEmbedder()
    result = knowledge_service.reindex(db_session, "ws-1", embedder=fake)
    assert result["embedded"] == doc["chunk_count"]
    assert result["skipped"] == 0
    # Repeat reindex is a no-op (nothing stale).
    again = knowledge_service.reindex(db_session, "ws-1", embedder=fake)
    assert again["embedded"] == 0
    assert again["skipped"] == doc["chunk_count"]
    # Now the paraphrase cites semantically.
    found = knowledge_service.search(
        db_session, "ws-1", "money back please", embedder=fake
    )
    assert found["citations"][0]["match"] == "semantic"


async def test_model_change_ignores_stale_vectors_until_reindex(db_session):
    _ingest(db_session, embedder=FakeEmbedder(model="fake-embed-1"))
    new_model = FakeEmbedder(model="fake-embed-2")
    found = knowledge_service.search(
        db_session, "ws-1", "money back please", embedder=new_model
    )
    # Vectors from the old model must not be compared against the new.
    assert found["citations"] == []
    result = knowledge_service.reindex(db_session, "ws-1", embedder=new_model)
    assert result["embedded"] == result["total_chunks"]
    found = knowledge_service.search(
        db_session, "ws-1", "money back please", embedder=new_model
    )
    assert found["citations"][0]["match"] == "semantic"


async def test_reindex_without_provider_is_a_plain_error(db_session):
    _ingest(db_session)
    with pytest.raises(knowledge_service.KnowledgeError, match="No embedding"):
        knowledge_service.reindex(
            db_session, "ws-1", resolve_embeddings=False
        )


# ─── Storage hygiene ──────────────────────────────────────────────


async def test_chunks_api_shape_strips_vectors_and_delete_clears(db_session):
    fake = FakeEmbedder()
    doc = _ingest(db_session, embedder=fake)
    chunks = knowledge_service.document_chunks(db_session, "ws-1", doc["id"])
    assert chunks and all("embedding" not in c for c in chunks)
    assert all(c["embedding_model"] == "fake-embed-1" for c in chunks)

    assert knowledge_service.delete_document(db_session, "ws-1", doc["id"])
    raw = db_session.query(KNOWLEDGE_CHUNKS, "document_id", doc["id"])
    assert raw and all("embedding" not in r for r in raw)
    found = knowledge_service.search(
        db_session, "ws-1", "money back please", embedder=fake
    )
    assert found["citations"] == []


# ─── Resolver: reuse existing provider config, opt-in only ────────


def _seed_workspace(db, ws="ws-1", settings=None, is_demo=False):
    db.set(WORKSPACES, ws, stamp({
        "id": ws, "name": "WS", "settings": settings or {},
        "is_demo": is_demo,
    }))


def _seed_provider(db, provider="openai", config=None):
    db.set(PROVIDER_CONFIGS, provider, {
        "id": provider,
        "provider": provider,
        "encrypted_api_key": provider_service._encrypt_key("sk-test-123"),
        "base_url": "https://api.openai.com/v1",
        "default_model": "gpt-4o-mini",
        "config": config,
        "is_active": True,
    })


async def test_resolver_none_until_opted_in(db_session):
    _seed_workspace(db_session)
    _seed_provider(db_session)
    # A configured chat provider alone never enables embeddings.
    assert embedding_service.resolve_embedder(db_session, "ws-1") is None

    status = embedding_service.set_embedding_config(
        db_session, "ws-1", "openai", "text-embedding-3-small"
    )
    assert status["configured"] is True
    assert status["provider"] == "openai"
    assert status["model"] == "text-embedding-3-small"
    embedder = embedding_service.resolve_embedder(db_session, "ws-1")
    assert isinstance(embedder, ProviderEmbedder)
    assert embedder.model == "text-embedding-3-small"
    assert embedder.base_url == "https://api.openai.com/v1"

    cleared = embedding_service.set_embedding_config(
        db_session, "ws-1", None, None
    )
    assert cleared["configured"] is False
    assert embedding_service.resolve_embedder(db_session, "ws-1") is None


async def test_resolver_provider_config_embedding_model_and_demo_guard(db_session):
    _seed_workspace(db_session)
    _seed_provider(db_session, config={"embedding_model": "text-embedding-3-small"})
    embedder = embedding_service.resolve_embedder(db_session, "ws-1")
    assert embedder is not None and embedder.model == "text-embedding-3-small"

    # Demo workspace never resolves: guest search spends no quota.
    _seed_workspace(db_session, ws="demo-ws", is_demo=True)
    assert embedding_service.resolve_embedder(db_session, "demo-ws") is None


async def test_set_config_requires_configured_provider_key(db_session):
    _seed_workspace(db_session)
    with pytest.raises(ValueError, match="No API key"):
        embedding_service.set_embedding_config(
            db_session, "ws-1", "openai", "text-embedding-3-small"
        )


# ─── Wire format ──────────────────────────────────────────────────


async def test_provider_embedder_wire_format(monkeypatch):
    from app.services import ssrf_guard

    monkeypatch.setattr(
        ssrf_guard, "pinned_target",
        lambda url, **kw: ssrf_guard.PinnedTarget(url=url),
    )
    seen = {}

    class FakeClient:
        def __init__(self, **kwargs):
            seen["client_kwargs"] = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, json=None, headers=None, extensions=None):
            seen.update(url=url, json=json, headers=headers)
            return httpx.Response(200, json={"data": [
                {"index": 1, "embedding": [0.0, 1.0]},
                {"index": 0, "embedding": [1.0, 0.0]},
            ]})

    monkeypatch.setattr(httpx, "Client", FakeClient)
    embedder = ProviderEmbedder(
        provider="openai", model="text-embedding-3-small",
        base_url="https://api.openai.com/v1/", api_key="sk-secret",
    )
    vectors = embedder.embed(["one", "two"])
    assert vectors == [[1.0, 0.0], [0.0, 1.0]]  # reordered by index
    assert seen["url"] == "https://api.openai.com/v1/embeddings"
    assert seen["json"] == {
        "model": "text-embedding-3-small", "input": ["one", "two"],
    }
    assert seen["headers"]["Authorization"] == "Bearer sk-secret"


async def test_provider_embedder_error_never_leaks_key(monkeypatch):
    from app.services import ssrf_guard

    monkeypatch.setattr(
        ssrf_guard, "pinned_target",
        lambda url, **kw: ssrf_guard.PinnedTarget(url=url),
    )

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, *a, **kw):
            return httpx.Response(500, json={"error": "boom"})

    monkeypatch.setattr(httpx, "Client", FakeClient)
    embedder = ProviderEmbedder(
        provider="openai", model="m",
        base_url="https://api.openai.com/v1", api_key="sk-secret",
    )
    with pytest.raises(EmbeddingError) as excinfo:
        embedder.embed(["one"])
    assert "500" in str(excinfo.value)
    assert "sk-secret" not in str(excinfo.value)


# ─── API surface ──────────────────────────────────────────────────


async def test_api_status_config_reindex_and_semantic_search(
    client, auth_headers, test_workspace, db_session, monkeypatch
):
    base = f"/api/v1/workspaces/{test_workspace['id']}/knowledge"
    status = await client.get(f"{base}/embeddings/status", headers=auth_headers)
    assert status.status_code == 200, status.text
    assert status.json()["configured"] is False
    assert status.json()["available_providers"] == []

    # Config without a provider key is a plain 400, not a silent no-op.
    bad = await client.put(
        f"{base}/embeddings/config",
        json={"provider": "openai", "model": "text-embedding-3-small"},
        headers=auth_headers,
    )
    assert bad.status_code == 400

    # Reindex before opt-in: plain error.
    early = await client.post(f"{base}/embeddings/reindex", headers=auth_headers)
    assert early.status_code == 400

    _seed_provider(db_session)
    ok = await client.put(
        f"{base}/embeddings/config",
        json={"provider": "openai", "model": "text-embedding-3-small"},
        headers=auth_headers,
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["configured"] is True
    assert ok.json()["available_providers"] == ["openai"]

    # Ingest + search with the fake embedder resolved in place of the
    # real provider (the config above proves the opt-in wiring).
    fake = FakeEmbedder(model="text-embedding-3-small")
    monkeypatch.setattr(
        embedding_service, "resolve_embedder", lambda db, ws: fake
    )
    ingested = await client.post(
        f"{base}/documents",
        json={"name": "policy.md", "content": DOC},
        headers=auth_headers,
    )
    assert ingested.status_code == 201, ingested.text
    assert ingested.json()["embedded_chunk_count"] == ingested.json()["chunk_count"]

    found = await client.get(
        f"{base}/search",
        params={"q": "money back please"},
        headers=auth_headers,
    )
    assert found.status_code == 200, found.text
    body = found.json()
    assert body["sufficient"] is True
    assert body["citations"][0]["n"] == 1
    assert body["citations"][0]["match"] == "semantic"
    assert "14 days" in body["citations"][0]["excerpt"]

    reindexed = await client.post(
        f"{base}/embeddings/reindex", headers=auth_headers
    )
    assert reindexed.status_code == 200, reindexed.text
    assert reindexed.json()["embedded"] == 0  # already embedded at ingest

    cleared = await client.put(
        f"{base}/embeddings/config", json={}, headers=auth_headers
    )
    assert cleared.status_code == 200
