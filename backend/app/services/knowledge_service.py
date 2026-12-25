"""Workspace knowledge: parse preview, chunked ingest, cited search.

Retrieval is keyword scoring over stored chunks by default. A
workspace may opt in to embeddings (#377, see embedding_service):
ingest then stores a vector per chunk and search merges cosine
similarity with the keyword score, so a paraphrased question can
cite a chunk that shares no words with it. With no embedding
provider configured, search is the keyword path exactly as before,
same scores, same response shape. Either way citations are real
stored chunks, numbered, never fabricated: no hit above the
similarity floor means an honest empty result.

What it guarantees is the part users were missing: you see the
exact chunks before anything is stored, every chunk keeps its
document, position and character offsets, and search returns those
chunks as numbered citations instead of an uncheckable summary.
An agent with ``config.knowledge_enabled`` gets the top chunks for
the run input injected as numbered sources and is told to cite
them; the citations that were actually injected are stored on the
run row, so the trace shows what the answer could have used.

Parse preview runs the real parser and chunker and stores nothing.
Ingest re-runs the same code and stores the result, so the preview
cannot promise chunks the ingest then changes.
"""

from __future__ import annotations

import hashlib
import io
import re

from app.core.collections import KNOWLEDGE_CHUNKS, KNOWLEDGE_DOCUMENTS
from app.core.db import AnyDB, now_iso, stamp

MAX_CONTENT_CHARS = 2_000_000
CHUNK_TARGET_CHARS = 1200
CHUNK_OVERLAP_CHARS = 150
PREVIEW_CHUNK_LIMIT = 50
# PDF ingest caps: bytes in, pages parsed. Extracted text still has
# to fit MAX_CONTENT_CHARS, so a small file cannot expand unbounded.
MAX_PDF_BYTES = 10 * 1024 * 1024
MAX_PDF_PAGES = 200

TEXT_EXTENSIONS = (".txt", ".md", ".markdown", ".csv", ".json", ".log", ".rst")


class KnowledgeError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        self.message = message
        self.status_code = status_code
        super().__init__(self.message)


def _validate(name: str, content: str) -> str:
    name = (name or "").strip()
    if not name:
        raise KnowledgeError("Document needs a name")
    if len(name) > 256:
        raise KnowledgeError("Document name is too long (256 chars max)")
    if content is None or not str(content).strip():
        raise KnowledgeError(
            "Document is empty after parsing. Nothing was stored: "
            "check the file actually contains text."
        )
    content = str(content)
    if len(content) > MAX_CONTENT_CHARS:
        raise KnowledgeError(
            f"Document is too large ({len(content)} chars, "
            f"{MAX_CONTENT_CHARS} max). Split it and ingest the parts.",
            status_code=413,
        )
    if "\x00" in content:
        raise KnowledgeError(
            "This looks like a binary file, not text. Knowledge ingest "
            "takes text, Markdown, CSV, JSON or PDF; for a PDF use the "
            "PDF upload so its text is extracted page by page."
        )
    return content


def _heading_of(block: str) -> str | None:
    first = block.strip().splitlines()[0].strip() if block.strip() else ""
    if first.startswith("#"):
        return first.lstrip("#").strip() or None
    return None


def chunk_text(content: str) -> tuple[list[dict], list[str]]:
    """Split on blank lines / headings first, size second.

    Each chunk carries char offsets into the original content so a
    citation can point at the exact span. Tables (runs of ``|`` or
    comma rows) are kept whole where they fit and flagged when a
    chunk boundary had to cut one.
    """
    warnings: list[str] = []
    blocks: list[tuple[int, str]] = []
    pos = 0
    for raw in re.split(r"\n\s*\n", content):
        start = content.find(raw, pos) if raw else pos
        if raw.strip():
            blocks.append((start, raw))
        pos = start + len(raw)

    chunks: list[dict] = []
    current: list[tuple[int, str]] = []
    current_len = 0
    heading: str | None = None

    def flush() -> None:
        nonlocal current, current_len
        if not current:
            return
        text = "\n\n".join(b for _s, b in current)
        start = current[0][0]
        chunks.append(
            {
                "index": len(chunks),
                "text": text,
                "char_start": start,
                "char_end": start + len(text),
                "heading": heading,
            }
        )
        current = []
        current_len = 0

    for start, block in blocks:
        block_heading = _heading_of(block)
        if block_heading and current:
            flush()
        if block_heading:
            heading = block_heading
        if len(block) > CHUNK_TARGET_CHARS:
            flush()
            # One oversized block: window it with overlap, on
            # sentence-ish boundaries where possible.
            offset = 0
            while offset < len(block):
                end = min(offset + CHUNK_TARGET_CHARS, len(block))
                if end < len(block):
                    cut = block.rfind(". ", offset, end)
                    if cut > offset + CHUNK_TARGET_CHARS // 2:
                        end = cut + 1
                piece = block[offset:end]
                chunks.append(
                    {
                        "index": len(chunks),
                        "text": piece,
                        "char_start": start + offset,
                        "char_end": start + offset + len(piece),
                        "heading": heading,
                    }
                )
                if end >= len(block):
                    break
                offset = max(end - CHUNK_OVERLAP_CHARS, offset + 1)
            if "|" in block or block.count(",") > 20:
                warnings.append(
                    "A long table-like block was split across chunks; "
                    "check the preview around it before ingesting."
                )
            continue
        if current and current_len + len(block) > CHUNK_TARGET_CHARS:
            flush()
        current.append((start, block))
        current_len += len(block) + 2
    flush()

    if not chunks:
        warnings.append("No chunks produced: the document has no readable text.")
    tiny = sum(1 for c in chunks if len(c["text"].strip()) < 40)
    if tiny and len(chunks) > 1:
        warnings.append(
            f"{tiny} chunk{'' if tiny == 1 else 's'} {'is' if tiny == 1 else 'are'} very short (under 40 chars); "
            f"{'it' if tiny == 1 else 'they'} rarely help{'s' if tiny == 1 else ''} retrieval."
        )
    return chunks, warnings


def parse_preview(name: str, content: str) -> dict:
    """Real parse + chunk, nothing stored."""
    content = _validate(name, content)
    chunks, warnings = chunk_text(content)
    return {
        "name": name.strip(),
        "char_count": len(content),
        "chunk_count": len(chunks),
        "chunks": chunks[:PREVIEW_CHUNK_LIMIT],
        "chunks_truncated": len(chunks) > PREVIEW_CHUNK_LIMIT,
        "warnings": warnings,
        "content_hash": hashlib.sha256(content.encode()).hexdigest(),
    }


def _resolve_embedder(db: AnyDB, workspace_id: str, embedder, resolve: bool):
    if embedder is not None:
        return embedder
    if not resolve:
        return None
    from app.services import embedding_service

    return embedding_service.resolve_embedder(db, str(workspace_id))


def _embed_texts(embedder, texts: list[str]) -> list[list[float]]:
    """Embed with shape validation; raises EmbeddingError on any mismatch."""
    from app.services.embedding_service import EmbeddingError

    vectors = embedder.embed(texts)
    if len(vectors) != len(texts):
        raise EmbeddingError(
            f"Embedder returned {len(vectors)} vectors for {len(texts)} texts."
        )
    dims = {len(v) for v in vectors}
    if len(dims) != 1 or 0 in dims:
        raise EmbeddingError("Embedder returned inconsistent vector sizes.")
    return [[float(v) for v in vec] for vec in vectors]


def _store_document(db, workspace_id, name, content, chunks, warnings, *,
                    user_id, embedder, resolve_embeddings, extra_doc=None):
    """Store parsed chunks (text or PDF) with optional embeddings.

    An embedding failure never loses the document: it is stored
    keyword-only with a warning saying so, and reindex can fill the
    vectors in later.
    """
    if not chunks:
        raise KnowledgeError("No chunks produced; nothing was stored.")
    resolved = _resolve_embedder(db, workspace_id, embedder, resolve_embeddings)
    vectors: list[list[float]] | None = None
    if resolved is not None:
        from app.services.embedding_service import EmbeddingError

        try:
            vectors = _embed_texts(resolved, [c["text"] for c in chunks])
        except EmbeddingError as exc:
            warnings = [
                *warnings,
                f"Embedding failed ({exc}) Stored for keyword search "
                "only; run reindex once the provider works.",
            ]
    doc = stamp(
        {
            "workspace_id": str(workspace_id),
            "name": name.strip(),
            "char_count": len(content),
            "chunk_count": len(chunks),
            "content_hash": hashlib.sha256(content.encode()).hexdigest(),
            "warnings": warnings,
            "created_by": str(user_id) if user_id else None,
            **(extra_doc or {}),
        }
    )
    if resolved is not None:
        doc["embedding_model"] = resolved.model
        doc["embedded_chunk_count"] = len(chunks) if vectors else 0
    db.add(KNOWLEDGE_DOCUMENTS, doc)
    for i, chunk in enumerate(chunks):
        row = {
            "workspace_id": str(workspace_id),
            "document_id": str(doc["id"]),
            "document_name": doc["name"],
            "index": chunk["index"],
            "text": chunk["text"],
            "char_start": chunk["char_start"],
            "char_end": chunk["char_end"],
            "heading": chunk["heading"],
            "page_number": chunk.get("page_number"),
        }
        if vectors is not None:
            row["embedding"] = vectors[i]
            row["embedding_model"] = resolved.model
        db.add(KNOWLEDGE_CHUNKS, stamp(row))
    return {**doc, "chunks": chunks[:PREVIEW_CHUNK_LIMIT]}


def ingest(
    db: AnyDB,
    workspace_id: str,
    name: str,
    content: str,
    *,
    user_id: str | None,
    embedder=None,
    resolve_embeddings: bool = True,
) -> dict:
    """Store the document and its chunks. Same parse as the preview."""
    content = _validate(name, content)
    chunks, warnings = chunk_text(content)
    return _store_document(
        db, workspace_id, name, content, chunks, warnings,
        user_id=user_id, embedder=embedder,
        resolve_embeddings=resolve_embeddings,
        extra_doc={"source_format": "text"},
    )


# ─── PDF ingest ──────────────────────────────────────────────────────
# pypdf (BSD-3-Clause, pure Python) extracts the text layer page by
# page. PyMuPDF is faster but AGPL/commercial, so it stays out. There
# is no OCR here: a scanned or image-only PDF has no text layer and
# is refused honestly instead of storing empty chunks.

def extract_pdf_pages(data: bytes) -> list[tuple[int, str]]:
    """(1-based page number, extracted text) for every page."""
    if not data:
        raise KnowledgeError("PDF file is empty. Nothing was stored.")
    if len(data) > MAX_PDF_BYTES:
        raise KnowledgeError(
            f"PDF is too large ({len(data)} bytes, {MAX_PDF_BYTES} max). "
            "Split it and ingest the parts.",
            status_code=413,
        )
    if not data.lstrip().startswith(b"%PDF"):
        raise KnowledgeError(
            "This file is not a PDF (no %PDF header). Upload a real "
            "PDF, or paste its text instead."
        )
    try:
        from pypdf import PdfReader
        from pypdf.errors import PdfReadError
    except ImportError:
        raise KnowledgeError(
            "PDF support is not installed on this server (pypdf missing).",
            status_code=503,
        ) from None
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            # Try the empty password some producers set; a real
            # password means we cannot read it and say so.
            try:
                unlocked = reader.decrypt("")
            except Exception:  # noqa: BLE001 - any decrypt failure means locked
                unlocked = 0
            if not unlocked:
                raise KnowledgeError(
                    "This PDF is password protected, so its text cannot "
                    "be extracted. Remove the password and upload again."
                )
        if len(reader.pages) > MAX_PDF_PAGES:
            raise KnowledgeError(
                f"PDF has {len(reader.pages)} pages ({MAX_PDF_PAGES} max). "
                "Split it and ingest the parts.",
                status_code=413,
            )
        pages = []
        for number, page in enumerate(reader.pages, start=1):
            try:
                text = page.extract_text() or ""
            except Exception:  # noqa: BLE001 - one bad page, others still count
                text = ""
            pages.append((number, text.strip()))
    except KnowledgeError:
        raise
    except PdfReadError as exc:
        raise KnowledgeError(
            f"Could not parse this PDF ({exc}). It may be corrupt; "
            "export it again and retry."
        ) from None
    except Exception as exc:  # noqa: BLE001 - malformed xref tables etc.
        raise KnowledgeError(
            f"Could not parse this PDF ({exc}). It may be corrupt; "
            "export it again and retry."
        ) from None
    if not any(text for _n, text in pages):
        raise KnowledgeError(
            "No extractable text in this PDF. It looks scanned or "
            "image-only, and AgentOS does not run OCR, so nothing was "
            "stored. Run OCR elsewhere or paste the text instead."
        )
    return pages


def _chunk_pdf_pages(pages: list[tuple[int, str]]):
    """Chunk per page so every chunk knows its page number.

    Char offsets point into the joined extracted text (pages joined
    with a blank line), same contract as text ingest.
    """
    chunks: list[dict] = []
    warnings: list[str] = []
    parts: list[str] = []
    offset = 0
    empty_pages = []
    for number, text in pages:
        if not text:
            empty_pages.append(number)
            continue
        page_chunks, page_warnings = chunk_text(text)
        warnings.extend(page_warnings)
        for chunk in page_chunks:
            chunks.append({
                **chunk,
                "index": len(chunks),
                "char_start": offset + chunk["char_start"],
                "char_end": offset + chunk["char_end"],
                "page_number": number,
            })
        parts.append(text)
        offset += len(text) + 2
    if empty_pages:
        shown = ", ".join(str(n) for n in empty_pages[:10])
        warnings.append(
            f"{len(empty_pages)} page(s) had no extractable text "
            f"(page {shown}); they contribute no chunks. Scanned "
            "pages need OCR before ingest."
        )
    return "\n\n".join(parts), chunks, warnings


def _parse_pdf(name: str, data: bytes):
    name = (name or "").strip()
    if not name:
        raise KnowledgeError("Document needs a name")
    if len(name) > 256:
        raise KnowledgeError("Document name is too long (256 chars max)")
    pages = extract_pdf_pages(data)
    content, chunks, warnings = _chunk_pdf_pages(pages)
    if len(content) > MAX_CONTENT_CHARS:
        raise KnowledgeError(
            f"Extracted PDF text is too large ({len(content)} chars, "
            f"{MAX_CONTENT_CHARS} max). Split it and ingest the parts.",
            status_code=413,
        )
    return name, content, chunks, warnings, len(pages)


def parse_preview_pdf(name: str, data: bytes) -> dict:
    """Real PDF parse + chunk, nothing stored. Same code as ingest."""
    name, content, chunks, warnings, page_count = _parse_pdf(name, data)
    return {
        "name": name,
        "source_format": "pdf",
        "page_count": page_count,
        "char_count": len(content),
        "chunk_count": len(chunks),
        "chunks": chunks[:PREVIEW_CHUNK_LIMIT],
        "chunks_truncated": len(chunks) > PREVIEW_CHUNK_LIMIT,
        "warnings": warnings,
        "content_hash": hashlib.sha256(content.encode()).hexdigest(),
    }


def ingest_pdf(
    db: AnyDB,
    workspace_id: str,
    name: str,
    data: bytes,
    *,
    user_id: str | None,
    embedder=None,
    resolve_embeddings: bool = True,
) -> dict:
    """Store a PDF as page-numbered chunks. Same parse as preview."""
    name, content, chunks, warnings, page_count = _parse_pdf(name, data)
    return _store_document(
        db, workspace_id, name, content, chunks, warnings,
        user_id=user_id, embedder=embedder,
        resolve_embeddings=resolve_embeddings,
        extra_doc={"source_format": "pdf", "page_count": page_count},
    )

def list_documents(db: AnyDB, workspace_id: str) -> list[dict]:
    rows = [
        r
        for r in db.query(KNOWLEDGE_DOCUMENTS, "workspace_id", str(workspace_id))
        if not r.get("deleted_at")
    ]
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return rows


def get_document(db: AnyDB, workspace_id: str, document_id: str) -> dict | None:
    row = db.get(KNOWLEDGE_DOCUMENTS, str(document_id))
    if row is None or row.get("deleted_at"):
        return None
    if str(row.get("workspace_id") or "") != str(workspace_id):
        return None
    return row


def _raw_document_chunks(
    db: AnyDB, workspace_id: str, document_id: str
) -> list[dict]:
    rows = [
        r
        for r in db.query(KNOWLEDGE_CHUNKS, "document_id", str(document_id))
        if str(r.get("workspace_id") or "") == str(workspace_id)
        and not r.get("deleted_at")
    ]
    rows.sort(key=lambda r: r.get("index") or 0)
    return rows


def document_chunks(db: AnyDB, workspace_id: str, document_id: str) -> list[dict]:
    rows = _raw_document_chunks(db, workspace_id, document_id)
    # Vectors stay server-side: they are large, useless to the UI,
    # and would bloat every chunks response.
    return [{k: v for k, v in r.items() if k != "embedding"} for r in rows]


def delete_document(db: AnyDB, workspace_id: str, document_id: str) -> bool:
    """Delete propagates to chunks at once: a deleted document must
    never keep answering from stale chunks."""
    doc = get_document(db, workspace_id, document_id)
    if doc is None:
        return False
    for chunk in _raw_document_chunks(db, workspace_id, document_id):
        chunk["deleted_at"] = now_iso()
        chunk["text"] = ""
        chunk.pop("embedding", None)
        chunk.pop("embedding_model", None)
        db.set(KNOWLEDGE_CHUNKS, str(chunk["id"]), chunk)
    doc["deleted_at"] = now_iso()
    db.set(KNOWLEDGE_DOCUMENTS, str(doc["id"]), doc)
    return True


_WORD = re.compile(r"[a-z0-9][a-z0-9_\-]*")
_STOP = {
    "the", "a", "an", "and", "or", "of", "to", "in", "is", "are",
    "what", "how", "when", "where", "which", "who", "do", "does",
    "for", "on", "with", "at", "by", "from", "it", "this", "that",
}


def _terms(text: str) -> list[str]:
    return [t for t in _WORD.findall((text or "").lower()) if t not in _STOP]


def _citation(n: int, row: dict, score: float) -> dict:
    text = str(row.get("text") or "")
    return {
        "n": n,
        "document_id": str(row.get("document_id")),
        "document_name": row.get("document_name"),
        "chunk_index": row.get("index"),
        "heading": row.get("heading"),
        "page_number": row.get("page_number"),
        "char_start": row.get("char_start"),
        "char_end": row.get("char_end"),
        "excerpt": text[:600],
        "score": round(float(score), 4),
    }


def search(
    db: AnyDB,
    workspace_id: str,
    query: str,
    *,
    limit: int = 5,
    embedder=None,
    resolve_embeddings: bool = True,
) -> dict:
    """Retrieval returning numbered citations.

    Keyword score is term frequency in the chunk plus heading and
    document-name bonuses, normalised by chunk length so one huge
    chunk does not win everything. The document name counts: a
    search for "refund" should find refund-policy.md even when the
    chunk text never repeats the word. When the workspace has an
    embedding provider configured and chunks carry vectors for
    that model, the query is embedded too and cosine similarity
    merges with the keyword
    score (half normalised keyword, half similarity), so a chunk
    can cite on meaning alone. Semantic-only hits must clear the
    similarity floor in embedding_service. No hit means an honest
    empty result, never a fabricated citation.

    With no embedder configured this is the keyword path exactly:
    same scores, same response shape, no extra fields. The
    ``retrieval``/``match``/``similarity`` fields appear only when
    an embedder was in play, and an embedding failure falls back
    to keyword results with ``embedding_error`` saying why.
    """
    query = (query or "").strip()
    if not query:
        raise KnowledgeError("Search needs a query")
    limit = max(1, min(int(limit or 5), 20))
    terms = _terms(query)
    resolved = _resolve_embedder(db, workspace_id, embedder, resolve_embeddings)
    if not terms and resolved is None:
        return {"query": query, "citations": [], "sufficient": False}
    rows = [
        r
        for r in db.query(KNOWLEDGE_CHUNKS, "workspace_id", str(workspace_id))
        if not r.get("deleted_at") and r.get("text")
    ]
    keyword: dict[str, float] = {}
    for row in rows:
        if not terms:
            break
        text = str(row.get("text") or "")
        lowered = text.lower()
        hits = sum(lowered.count(term) for term in terms)
        heading = str(row.get("heading") or "").lower()
        bonus = sum(2 for term in terms if term in heading)
        # Document name terms count like a heading: split on every
        # non-alphanumeric so refund-policy.md yields refund, policy,
        # md. A name-only match still cites the chunk.
        name_terms = set(
            re.findall(r"[a-z0-9]+", str(row.get("document_name") or "").lower())
        )
        name_bonus = sum(2 for term in terms if term in name_terms)
        if not hits and not name_bonus:
            continue
        bonus += name_bonus
        keyword[str(row["id"])] = (hits + bonus) / max(1.0, len(text) / 400.0)

    if resolved is None:
        scored = sorted(
            ((keyword[str(r["id"])], r) for r in rows if str(r["id"]) in keyword),
            key=lambda pair: pair[0],
            reverse=True,
        )
        citations = [
            _citation(i, row, score)
            for i, (score, row) in enumerate(scored[:limit], start=1)
        ]
        return {"query": query, "citations": citations, "sufficient": bool(citations)}

    from app.services.embedding_service import MIN_SIMILARITY, EmbeddingError, cosine

    embedded_rows = [
        r
        for r in rows
        if r.get("embedding") and r.get("embedding_model") == resolved.model
    ]
    similarity: dict[str, float] = {}
    embedding_error = None
    if embedded_rows:
        try:
            query_vector = _embed_texts(resolved, [query])[0]
        except EmbeddingError as exc:
            embedding_error = str(exc)
        else:
            for row in embedded_rows:
                sim = cosine(query_vector, [float(v) for v in row["embedding"]])
                if sim >= MIN_SIMILARITY:
                    similarity[str(row["id"])] = sim

    max_keyword = max(keyword.values(), default=0.0)
    merged = []
    for row in rows:
        row_id = str(row["id"])
        kw = keyword.get(row_id)
        sim = similarity.get(row_id)
        if kw is None and sim is None:
            continue
        score = 0.5 * (kw / max_keyword if kw and max_keyword else 0.0) + 0.5 * (
            sim or 0.0
        )
        merged.append((score, kw or 0.0, sim, row))
    merged.sort(key=lambda item: (item[0], item[1]), reverse=True)
    citations = []
    for i, (score, kw, sim, row) in enumerate(merged[:limit], start=1):
        cite = _citation(i, row, score)
        cite["match"] = (
            "hybrid" if kw and sim is not None else "semantic" if sim is not None else "keyword"
        )
        cite["similarity"] = round(float(sim), 4) if sim is not None else None
        citations.append(cite)
    if similarity and keyword:
        retrieval = "hybrid"
    elif similarity:
        retrieval = "semantic"
    else:
        retrieval = "keyword"
    result = {
        "query": query,
        "citations": citations,
        "sufficient": bool(citations),
        "retrieval": retrieval,
        "embedding_model": resolved.model,
    }
    if embedding_error:
        result["embedding_error"] = embedding_error
    return result


def reindex(
    db: AnyDB, workspace_id: str, *, embedder=None, resolve_embeddings: bool = True
) -> dict:
    """Embed chunks that have no vector for the current model.

    Covers documents ingested before embeddings were configured,
    after a model change, or after an ingest-time provider failure.
    Already-embedded chunks are skipped, so a repeat run is free.
    """
    resolved = _resolve_embedder(db, workspace_id, embedder, resolve_embeddings)
    if resolved is None:
        raise KnowledgeError(
            "No embedding provider is configured for this workspace. "
            "Pick a provider and embedding model first; search stays "
            "keyword-only until then."
        )
    from app.services.embedding_service import EmbeddingError

    rows = [
        r
        for r in db.query(KNOWLEDGE_CHUNKS, "workspace_id", str(workspace_id))
        if not r.get("deleted_at") and r.get("text")
    ]
    stale = [
        r
        for r in rows
        if not r.get("embedding") or r.get("embedding_model") != resolved.model
    ]
    if stale:
        try:
            vectors = _embed_texts(resolved, [str(r["text"]) for r in stale])
        except EmbeddingError as exc:
            raise KnowledgeError(str(exc), status_code=502) from None
        for row, vector in zip(stale, vectors):
            row["embedding"] = vector
            row["embedding_model"] = resolved.model
            db.set(KNOWLEDGE_CHUNKS, str(row["id"]), row)
    # Keep each document's embedded count honest after the fill-in.
    by_doc: dict[str, list[dict]] = {}
    for row in rows:
        by_doc.setdefault(str(row.get("document_id")), []).append(row)
    for doc_id, doc_rows in by_doc.items():
        doc = get_document(db, workspace_id, doc_id)
        if doc is None:
            continue
        doc["embedding_model"] = resolved.model
        doc["embedded_chunk_count"] = sum(
            1
            for r in doc_rows
            if r.get("embedding") and r.get("embedding_model") == resolved.model
        )
        db.set(KNOWLEDGE_DOCUMENTS, doc_id, doc)
    return {
        "model": resolved.model,
        "embedded": len(stale),
        "skipped": len(rows) - len(stale),
        "total_chunks": len(rows),
    }


def citation_context(citations: list[dict]) -> str:
    """The numbered-source block injected into an agent run."""
    if not citations:
        return (
            "Workspace knowledge was searched for this question and "
            "no matching source was found. Say the sources are "
            "insufficient instead of guessing from memory."
        )
    lines = [
        "Answer using the numbered workspace sources below where "
        "they cover the question. Cite every claim taken from a "
        "source as [1], [2] and so on, matching these numbers. If "
        "the sources do not cover part of the question, say so "
        "plainly instead of filling the gap.",
        "",
    ]
    for cite in citations:
        where = cite.get("document_name") or "document"
        if cite.get("heading"):
            where += f" / {cite['heading']}"
        if cite.get("page_number"):
            where += f", page {cite['page_number']}"
        lines.append(f"[{cite['n']}] {where} (chunk {cite.get('chunk_index')})")
        lines.append(str(cite.get("excerpt") or ""))
        lines.append("")
    return "\n".join(lines).strip()
