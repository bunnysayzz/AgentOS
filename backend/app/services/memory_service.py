"""Memory Engine service - CRUD, keyword search, session management (Firestore)."""

from app.core.collections import AGENTS, MEMORY
from app.core.db import AnyDB, normalize_iso, now_iso, stamp
from app.schemas.memory import MemoryEntryCreate

# ─── Errors ──────────────────────────────────────────


class MemoryError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        self.message = message
        self.status_code = status_code
        super().__init__(self.message)


# ─── CRUD ──────────────────────────────────────────


async def create_entry(
    db: AnyDB,
    entry_in: MemoryEntryCreate,
    workspace_id: str | None = None,
    agent_id: str | None = None,
    proposed: bool = False,
) -> dict:
    """Store a new memory entry.

    proposed=True is the memory inbox: an agent/MCP-written fact lands
    pending and search will not return it until a human approves it.
    Conversation turns and user-written entries are approved at once,
    or chat continuity would wait on inbox triage.
    """
    entry = stamp({
        "workspace_id": str(workspace_id) if workspace_id else None,
        "agent_id": str(agent_id) if agent_id else None,
        "session_id": entry_in.session_id,
        "role": entry_in.role,
        "content": entry_in.content,
        "memory_type": entry_in.memory_type,
        "entry_metadata": entry_in.metadata,
        "importance_score": None,
        "pinned": bool(entry_in.pinned),
        "review_status": "pending" if proposed else "approved",
        "access_count": 0,
        "valid_from": now_iso(),
        "valid_to": None,
        "superseded_by": None,
        "supersedes": None,
    })
    db.add(MEMORY, entry)
    return entry


async def get_entry(db: AnyDB, entry_id: str) -> dict | None:
    return db.get(MEMORY, str(entry_id))


async def list_session_memory(
    db: AnyDB,
    session_id: str,
    agent_id: str | None = None,
    limit: int = 100,
    workspace_id: str | None = None,
) -> list[dict]:
    """Get all memory entries for a conversation session.

    Scoped to the workspace: session ids are caller-chosen strings,
    so an unscoped query hands one workspace's session to any other
    workspace that guesses the id.
    """
    rows = [r for r in db.query(MEMORY, "session_id", session_id) if not r.get("deleted_at")]
    if workspace_id:
        rows = [r for r in rows if str(r.get("workspace_id") or "") == str(workspace_id)]
    if agent_id:
        rows = [r for r in rows if str(r.get("agent_id") or "") == str(agent_id)]
    rows.sort(key=lambda r: normalize_iso(r.get("created_at")))
    return rows[:limit]


async def list_agent_memory(
    db: AnyDB,
    agent_id: str,
    memory_type: str | None = None,
    page: int = 1,
    page_size: int = 50,
) -> tuple[list[dict], int]:
    """List all memory for an agent.

    A deleted agent has no listable memory: deleting an agent keeps
    its rows (they belong to the workspace session, not the agent),
    and this guard keeps them from surfacing by agent id again.
    """
    agent = db.get(AGENTS, str(agent_id))
    if agent is not None and agent.get("deleted_at"):
        return [], 0
    rows = [
        r for r in db.query(MEMORY, "agent_id", str(agent_id))
        if not r.get("deleted_at")
        and (memory_type is None or r.get("memory_type") == memory_type)
    ]
    rows.sort(key=lambda r: normalize_iso(r.get("created_at")), reverse=True)
    total = len(rows)
    start = (page - 1) * page_size
    return rows[start : start + page_size], total


async def list_workspace_memory(
    db: AnyDB,
    workspace_id: str,
    agent_id: str | None = None,
    memory_type: str | None = None,
    limit: int = 50,
) -> list[dict]:
    """List memory entries for a workspace."""
    rows = [
        r for r in db.query(MEMORY, "workspace_id", str(workspace_id))
        if not r.get("deleted_at")
        and (agent_id is None or str(r.get("agent_id") or "") == str(agent_id))
        and (memory_type is None or r.get("memory_type") == memory_type)
    ]
    rows.sort(key=lambda r: normalize_iso(r.get("created_at")), reverse=True)
    return rows[:limit]


async def list_workspace_sessions(
    db: AnyDB,
    workspace_id: str,
    limit: int = 50,
) -> list[dict]:
    """List session summaries for a workspace (Zep-style list endpoint).

    Groups the workspace's entries by session_id so the UI can show a
    clickable session list instead of asking the user to paste an ID
    they were never shown. Each summary carries the entry count, first
    and last activity, the agents that wrote to the session, and a
    preview taken from the earliest user message.
    """
    rows = [
        r for r in db.query(MEMORY, "workspace_id", str(workspace_id))
        if not r.get("deleted_at") and r.get("session_id")
    ]
    rows.sort(key=lambda r: normalize_iso(r.get("created_at")))
    by_session: dict[str, dict] = {}
    for r in rows:
        sid = str(r.get("session_id"))
        cur = by_session.get(sid)
        if cur is None:
            cur = {
                "session_id": sid,
                "entry_count": 0,
                "first_created_at": r.get("created_at"),
                "last_created_at": r.get("created_at"),
                "agent_ids": set(),
                "preview": None,
            }
            by_session[sid] = cur
        cur["entry_count"] += 1
        cur["last_created_at"] = r.get("created_at")
        if r.get("agent_id"):
            cur["agent_ids"].add(str(r.get("agent_id")))
        if cur["preview"] is None and (r.get("role") or "") == "user":
            text = (r.get("content") or "").strip()
            if text:
                cur["preview"] = text[:140]
    summaries = []
    for cur in by_session.values():
        if cur["preview"] is None:
            first = next((r for r in rows if str(r.get("session_id")) == cur["session_id"]), None)
            if first and (first.get("content") or "").strip():
                cur["preview"] = str(first.get("content")).strip()[:140]
        cur["agent_ids"] = sorted(cur["agent_ids"])
        summaries.append(cur)
    summaries.sort(key=lambda s: normalize_iso(s.get("last_created_at")), reverse=True)
    return summaries[:limit]


async def supersede_entry(db: AnyDB, entry: dict, new_content: str) -> dict:
    """Replace a fact with a newer one, keeping the old as history.

    The old entry gets valid_to = now and superseded_by pointing at
    the new entry; the new entry carries supersedes back. Nothing
    is deleted, so as_of search can still answer what was believed
    before. Pinned entries refuse: a pinned constraint is changed
    by unpinning first, never silently superseded.
    """
    if entry.get("pinned"):
        raise MemoryError("unpin this entry before superseding it", 400)
    if entry.get("valid_to"):
        raise MemoryError("this entry is already superseded", 400)
    if not str(new_content or "").strip():
        raise MemoryError("new content is required", 400)
    now = now_iso()
    new_entry = stamp({
        "workspace_id": entry.get("workspace_id"),
        "agent_id": entry.get("agent_id"),
        "session_id": entry.get("session_id"),
        "role": entry.get("role") or "user",
        "content": str(new_content).strip(),
        "memory_type": entry.get("memory_type") or "conversation",
        "entry_metadata": entry.get("entry_metadata"),
        "importance_score": entry.get("importance_score"),
        "pinned": False,
        "review_status": "approved",
        "access_count": 0,
        "valid_from": now,
        "valid_to": None,
        "superseded_by": None,
        "supersedes": str(entry.get("id")),
    })
    db.add(MEMORY, new_entry)
    new_id = new_entry["id"]
    old = dict(entry)
    old["valid_to"] = now
    old["superseded_by"] = str(new_id)
    db.set(MEMORY, str(entry["id"]), old)
    return new_entry


async def delete_entry(db: AnyDB, entry: dict) -> None:
    db.delete(MEMORY, entry["id"])


async def clear_session(db: AnyDB, session_id: str, workspace_id: str | None = None) -> int:
    """Clear all memory for a session. Returns count of deleted entries.

    Scoped to the workspace: without it, clearing a session id in one
    workspace wipes the same-named session everywhere else.
    """
    entries = [r for r in db.query(MEMORY, "session_id", session_id)]
    if workspace_id:
        entries = [r for r in entries if str(r.get("workspace_id") or "") == str(workspace_id)]
    # Pinned = keep forever: a session clear never deletes them.
    entries = [r for r in entries if not r.get("pinned")]
    for entry in entries:
        db.delete(MEMORY, entry["id"])
    return len(entries)


# ─── Search ─────────────────────────────────────────


async def search_memory(
    db: AnyDB,
    query: str,
    workspace_id: str | None = None,
    agent_id: str | None = None,
    memory_type: str | None = None,
    limit: int = 10,
    as_of: str | None = None,
    include_superseded: bool = False,
) -> list[dict]:
    """Simple keyword-based memory search (no vector embeddings yet).

    The workspace filter is pushed into the query, not applied in
    Python afterwards: the old code scanned the whole collection and
    filtered after, so a big instance paid a full scan per search.
    """
    if workspace_id:
        rows = [r for r in db.query(MEMORY, "workspace_id", str(workspace_id)) if not r.get("deleted_at")]
    else:
        rows = [r for r in db.query(MEMORY) if not r.get("deleted_at")]

    search_terms = query.lower().split()
    if search_terms:
        rows = [
            r for r in rows
            if all(term in (r.get("content") or "").lower() for term in search_terms)
        ]
    if agent_id:
        rows = [r for r in rows if str(r.get("agent_id") or "") == str(agent_id)]
    if memory_type:
        rows = [r for r in rows if r.get("memory_type") == memory_type]
    rows = [r for r in rows if (r.get("review_status") or "approved") == "approved"]
    # Temporal filter: current search never returns a superseded
    # fact. as_of asks what was true then, validity window contains
    # the instant. Legacy rows without valid_from count as valid
    # from their created_at.
    if as_of:
        rows = [
            r for r in rows
            if normalize_iso(r.get("valid_from") or r.get("created_at")) <= normalize_iso(as_of)
            and (not r.get("valid_to") or normalize_iso(as_of) < normalize_iso(r.get("valid_to")))
        ]
    elif not include_superseded:
        rows = [r for r in rows if not r.get("valid_to")]

    # importance desc (None treated as lowest), then created desc.
    # Unrated rows sort last: the tuple leads with "has a score", so
    # with reverse=True a scored row always beats an unscored one.
    rows.sort(
        key=lambda r: (
            bool(r.get("pinned")),
            r.get("importance_score") is not None,
            r.get("importance_score") or 0,
            normalize_iso(r.get("created_at")),
        ),
        reverse=True,
    )
    return rows[:limit]


# ─── Memory Consolidation ──────────────────────────

_SUMMARY_SYSTEM_PROMPT = (
    "You summarise conversation memory. Given old memory entries, write a "
    "short summary that keeps every durable fact, preference, decision and "
    "open thread, and drops greetings, repetition and filler. Use plain "
    "bullet lines, no preamble, no hedging. Keep it under 400 words."
)

# A summarisation that failed (no provider, provider error) answers with
# the gateway's simulated-failure text; that is not a summary.
_FAILED_SUMMARY_PREFIX = "⚠️ All providers unavailable"


async def _summarise_entries(
    db: AnyDB,
    entries: list[dict],
    workspace_id: str | None,
) -> str | None:
    """Summarise old entries with the configured provider.

    Returns the summary text, or None when no provider is configured or
    the call fails. Never raises: consolidation must still prune when
    summarisation cannot run.
    """
    if not entries:
        return None
    try:
        from app.services import provider_service
        from app.services.provider_metadata import get_provider_metadata

        configs = [
            c for c in await provider_service.list_provider_configs(db)
            if c.get("is_active")
        ]
        if not configs:
            return None
        # A workspace override counts too: a workspace whose only key is
        # an override still gets a real summary.
        model = None
        if workspace_id:
            overrides = await provider_service.list_workspace_provider_configs(
                db, str(workspace_id)
            )
            for o in overrides:
                if o.get("default_model"):
                    model = o["default_model"]
                    break
        if model is None:
            for c in configs:
                model = c.get("default_model") or get_provider_metadata(
                    c.get("provider") or ""
                ).get("default_model")
                if model:
                    break
        if not model:
            return None

        from app.schemas.mcp import ChatCompletionRequest, ChatMessage
        from app.services import mcp_service

        lines = []
        for e in entries[:20]:
            text = (e.get("content") or "").strip()
            if not text:
                continue
            lines.append(f"- [{e.get('role') or 'user'}] {text[:400]}")
        if not lines:
            return None
        response = await mcp_service.route_chat_completion(
            db=db,
            request=ChatCompletionRequest(
                model=model,
                messages=[
                    ChatMessage(role="system", content=_SUMMARY_SYSTEM_PROMPT),
                    ChatMessage(
                        role="user",
                        content="Summarise these memory entries:\n" + "\n".join(lines),
                    ),
                ],
                temperature=0.2,
                max_tokens=800,
            ),
            workspace_id=str(workspace_id) if workspace_id else None,
            # The consolidation call runs as the "memory" system agent,
            # not an unnamed gateway chat: its spend lands in the
            # by-agent breakdown under "memory" instead of "unknown".
            agent_id="memory",
        )
        content = (response.choices[0]["message"]["content"] or "").strip()
        if not content or content.startswith(_FAILED_SUMMARY_PREFIX):
            return None
        return content
    except Exception:
        return None


async def _consolidate(
    db: AnyDB,
    rows: list[dict],
    workspace_id: str | None,
    session_id: str | None,
    max_entries: int,
) -> dict:
    """Summarise the overflow, store the summary, then prune.

    Returns {"deleted", "summarized", "summary_entry_id"}. When no
    provider can summarise, the overflow is still pruned (the old
    behaviour) and ``summarized`` is False, so the caller can say so
    honestly instead of claiming a summary was made.
    """
    if len(rows) <= max_entries:
        return {"deleted": 0, "summarized": False, "summary_entry_id": None}
    rows = [r for r in rows if not r.get("pinned")]
    if len(rows) <= max_entries:
        return {"deleted": 0, "summarized": False, "summary_entry_id": None}
    rows.sort(key=lambda r: normalize_iso(r.get("created_at")))
    to_delete = rows[: len(rows) - max_entries]
    summary = await _summarise_entries(db, to_delete, workspace_id)
    summary_entry_id = None
    if summary:
        entry = await create_entry(
            db,
            MemoryEntryCreate(
                role="system",
                content=summary,
                memory_type="summary",
                session_id=session_id,
                metadata={"source": "consolidation", "summarised_entries": len(to_delete)},
            ),
            workspace_id=workspace_id,
            agent_id=to_delete[0].get("agent_id"),
        )
        summary_entry_id = str(entry["id"])
    for entry in to_delete:
        db.delete(MEMORY, entry["id"])
    return {
        "deleted": len(to_delete),
        "summarized": summary is not None,
        "summary_entry_id": summary_entry_id,
    }


async def consolidate_session_memory(
    db: AnyDB,
    session_id: str,
    agent_id: str | None = None,
    max_entries: int = 50,
    workspace_id: str | None = None,
) -> dict:
    """Summarise then trim a session's oldest entries past max_entries.

    Scoped to the workspace: the session id alone is not a boundary,
    so without the filter one workspace's consolidation prunes another
    workspace's session with the same id.
    """
    rows = [r for r in db.query(MEMORY, "session_id", session_id)]
    if workspace_id:
        rows = [r for r in rows if str(r.get("workspace_id") or "") == str(workspace_id)]
    if agent_id:
        rows = [r for r in rows if str(r.get("agent_id") or "") == str(agent_id)]
    if workspace_id is None:
        workspace_id = rows[0].get("workspace_id") if rows else None
    return await _consolidate(db, rows, workspace_id, session_id, max_entries)


async def consolidate_workspace_memory(
    db: AnyDB,
    workspace_id: str,
    max_entries: int = 50,
) -> dict:
    """Summarise then trim a workspace's oldest, least-important entries
    past ``max_entries``. Higher-importance entries are kept."""
    rows = [
        r for r in db.query(MEMORY, "workspace_id", str(workspace_id))
        if not r.get("deleted_at") and not r.get("pinned")
    ]
    # Delete the oldest, least-important overflow first: sort ascending by
    # (importance with None treated as lowest, then created_at), and drop the
    # head of the list. High-importance entries always survive trimming.
    rows.sort(key=lambda r: (
        r.get("importance_score") is not None,
        r.get("importance_score") or 0,
        normalize_iso(r.get("created_at")),
    ))
    overflow = rows[: max(0, len(rows) - max_entries)]
    if not overflow:
        return {"deleted": 0, "summarized": False, "summary_entry_id": None}
    summary = await _summarise_entries(db, overflow, workspace_id)
    summary_entry_id = None
    if summary:
        entry = await create_entry(
            db,
            MemoryEntryCreate(
                role="system",
                content=summary,
                memory_type="summary",
                session_id=None,
                metadata={"source": "consolidation", "summarised_entries": len(overflow)},
            ),
            workspace_id=workspace_id,
            agent_id=overflow[0].get("agent_id"),
        )
        summary_entry_id = str(entry["id"])
    for entry in overflow:
        db.delete(MEMORY, entry["id"])
    return {
        "deleted": len(overflow),
        "summarized": summary is not None,
        "summary_entry_id": summary_entry_id,
    }


async def update_entry(db: AnyDB, entry: dict, changes: dict) -> dict:
    """Edit a memory entry in place (content, pinned, importance).

    Only named fields change; edited_at is stamped so the UI can show
    the entry was corrected by a human, not written by the agent.
    """
    from app.core.db import now_iso

    for field in ("content", "pinned", "importance_score", "review_status"):
        if changes.get(field) is not None:
            entry[field] = changes[field]
    entry["edited_at"] = now_iso()
    db.set(MEMORY, entry["id"], entry)
    return entry


async def update_importance(
    db: AnyDB,
    entry_id: str,
    score: float,
) -> dict | None:
    """Update the importance score of a memory entry."""
    entry = await get_entry(db, entry_id)
    if entry:
        entry["importance_score"] = score
        entry["access_count"] = (entry.get("access_count") or 0) + 1
        db.set(MEMORY, entry["id"], entry)
    return entry

