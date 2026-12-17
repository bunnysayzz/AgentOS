"""Workspace knowledge: parse preview, chunked ingest, cited search.

Honest scope, stated plainly: retrieval is keyword scoring over
stored chunks (same family as memory search), not vector embeddings.
What it does guarantee is the part users were missing: you see the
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
import re

from app.core.collections import KNOWLEDGE_CHUNKS, KNOWLEDGE_DOCUMENTS
from app.core.db import AnyDB, now_iso, stamp

MAX_CONTENT_CHARS = 2_000_000
CHUNK_TARGET_CHARS = 1200
CHUNK_OVERLAP_CHARS = 150
PREVIEW_CHUNK_LIMIT = 50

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
            "takes text, Markdown, CSV or JSON today; export the "
            "document to one of those first."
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


def ingest(
    db: AnyDB, workspace_id: str, name: str, content: str, *, user_id: str | None
) -> dict:
    """Store the document and its chunks. Same parse as the preview."""
    content = _validate(name, content)
    chunks, warnings = chunk_text(content)
    if not chunks:
        raise KnowledgeError("No chunks produced; nothing was stored.")
    doc = stamp(
        {
            "workspace_id": str(workspace_id),
            "name": name.strip(),
            "char_count": len(content),
            "chunk_count": len(chunks),
            "content_hash": hashlib.sha256(content.encode()).hexdigest(),
            "warnings": warnings,
            "created_by": str(user_id) if user_id else None,
        }
    )
    db.add(KNOWLEDGE_DOCUMENTS, doc)
    for chunk in chunks:
        db.add(
            KNOWLEDGE_CHUNKS,
            stamp(
                {
                    "workspace_id": str(workspace_id),
                    "document_id": str(doc["id"]),
                    "document_name": doc["name"],
                    "index": chunk["index"],
                    "text": chunk["text"],
                    "char_start": chunk["char_start"],
                    "char_end": chunk["char_end"],
                    "heading": chunk["heading"],
                }
            ),
        )
    return {**doc, "chunks": chunks[:PREVIEW_CHUNK_LIMIT]}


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


def document_chunks(db: AnyDB, workspace_id: str, document_id: str) -> list[dict]:
    rows = [
        r
        for r in db.query(KNOWLEDGE_CHUNKS, "document_id", str(document_id))
        if str(r.get("workspace_id") or "") == str(workspace_id)
        and not r.get("deleted_at")
    ]
    rows.sort(key=lambda r: r.get("index") or 0)
    return rows


def delete_document(db: AnyDB, workspace_id: str, document_id: str) -> bool:
    """Delete propagates to chunks at once: a deleted document must
    never keep answering from stale chunks."""
    doc = get_document(db, workspace_id, document_id)
    if doc is None:
        return False
    for chunk in document_chunks(db, workspace_id, document_id):
        chunk["deleted_at"] = now_iso()
        chunk["text"] = ""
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


def search(
    db: AnyDB, workspace_id: str, query: str, *, limit: int = 5
) -> dict:
    """Keyword retrieval returning numbered citations.

    Score is term frequency in the chunk plus a heading bonus,
    normalised by chunk length so one huge chunk does not win
    everything. No hit means an honest empty result, never a
    fabricated citation.
    """
    query = (query or "").strip()
    if not query:
        raise KnowledgeError("Search needs a query")
    limit = max(1, min(int(limit or 5), 20))
    terms = _terms(query)
    if not terms:
        return {"query": query, "citations": [], "sufficient": False}
    rows = [
        r
        for r in db.query(KNOWLEDGE_CHUNKS, "workspace_id", str(workspace_id))
        if not r.get("deleted_at") and r.get("text")
    ]
    scored = []
    for row in rows:
        text = str(row.get("text") or "")
        lowered = text.lower()
        hits = sum(lowered.count(term) for term in terms)
        if not hits:
            continue
        heading = str(row.get("heading") or "").lower()
        bonus = sum(2 for term in terms if term in heading)
        score = (hits + bonus) / max(1.0, len(text) / 400.0)
        scored.append((score, row))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    citations = []
    for i, (score, row) in enumerate(scored[:limit], start=1):
        text = str(row.get("text") or "")
        citations.append(
            {
                "n": i,
                "document_id": str(row.get("document_id")),
                "document_name": row.get("document_name"),
                "chunk_index": row.get("index"),
                "heading": row.get("heading"),
                "char_start": row.get("char_start"),
                "char_end": row.get("char_end"),
                "excerpt": text[:600],
                "score": round(float(score), 4),
            }
        )
    return {
        "query": query,
        "citations": citations,
        "sufficient": bool(citations),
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
        lines.append(f"[{cite['n']}] {where} (chunk {cite.get('chunk_index')})")
        lines.append(str(cite.get("excerpt") or ""))
        lines.append("")
    return "\n".join(lines).strip()
