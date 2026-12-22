"""MemoryEntry and MemorySession GraphQL types (PR 6).

Mirror ``schemas/memory.py`` ``MemoryEntryResponse`` and
``MemorySessionSummary``. The nested ``entries`` connection on a
session runs under the session the parent resolver already
checked, through the same ``list_session_memory`` service the
REST session endpoint calls. Stored rows carry the metadata under
``entry_metadata`` (the Pydantic validation alias), so ``from_row``
reads that key first.
"""

from datetime import datetime, timezone

import strawberry
from strawberry.scalars import JSON
from strawberry.types import Info

from app.graphql.context import GraphQLContext
from app.graphql.pagination import CountedConnection, build_connection
from app.graphql.types.common import parse_datetime
from app.services import memory_service


@strawberry.type
class MemoryEntry:
    """One stored memory entry."""

    id: strawberry.ID
    workspace_id: strawberry.ID | None
    agent_id: strawberry.ID | None
    session_id: str | None
    role: str
    content: str
    memory_type: str
    importance_score: float | None
    pinned: bool
    valid_from: datetime | None
    valid_to: datetime | None
    superseded_by: strawberry.ID | None
    supersedes: strawberry.ID | None
    metadata: JSON | None
    created_at: datetime

    @staticmethod
    def from_row(row: dict) -> "MemoryEntry":
        return MemoryEntry(
            id=strawberry.ID(str(row.get("id") or "")),
            workspace_id=strawberry.ID(str(row.get("workspace_id")))
            if row.get("workspace_id")
            else None,
            agent_id=strawberry.ID(str(row.get("agent_id")))
            if row.get("agent_id")
            else None,
            session_id=row.get("session_id"),
            role=str(row.get("role") or "user"),
            content=str(row.get("content") or ""),
            memory_type=str(row.get("memory_type") or "conversation"),
            importance_score=row.get("importance_score"),
            pinned=bool(row.get("pinned")),
            valid_from=parse_datetime(row.get("valid_from")),
            valid_to=parse_datetime(row.get("valid_to")),
            superseded_by=strawberry.ID(str(row["superseded_by"]))
            if row.get("superseded_by")
            else None,
            supersedes=strawberry.ID(str(row["supersedes"]))
            if row.get("supersedes")
            else None,
            metadata=row.get("entry_metadata")
            if row.get("entry_metadata") is not None
            else row.get("metadata"),
            created_at=parse_datetime(row.get("created_at"))
            or datetime.now(timezone.utc),
        )


MemoryEntryConnection = CountedConnection[MemoryEntry]


@strawberry.type
class MemorySession:
    """One conversation session, summarised like the REST list."""

    session_id: str
    workspace_id: strawberry.ID | None
    entry_count: int
    first_created_at: datetime | None
    last_created_at: datetime | None
    agent_ids: list[str]
    preview: str | None

    @staticmethod
    def from_summary(row: dict, workspace_id: str | None = None) -> "MemorySession":
        agent_ids = row.get("agent_ids") or []
        return MemorySession(
            session_id=str(row.get("session_id") or ""),
            workspace_id=strawberry.ID(str(workspace_id))
            if workspace_id
            else (
                strawberry.ID(str(row.get("workspace_id")))
                if row.get("workspace_id")
                else None
            ),
            entry_count=int(row.get("entry_count") or 0),
            first_created_at=parse_datetime(row.get("first_created_at")),
            last_created_at=parse_datetime(row.get("last_created_at")),
            agent_ids=[str(agent_id) for agent_id in agent_ids],
            preview=row.get("preview"),
        )

    @staticmethod
    def from_entries(
        entries: list[dict], session_id: str, workspace_id: str | None = None
    ) -> "MemorySession | None":
        """Summarise one session from its entries, as the service does.

        None when the session has no entries.
        """
        if not entries:
            return None
        ordered = sorted(entries, key=lambda r: r.get("created_at") or "")
        agent_ids = sorted(
            {str(r.get("agent_id")) for r in entries if r.get("agent_id")}
        )
        preview = None
        for row in ordered:
            if (row.get("role") or "") == "user" and (row.get("content") or "").strip():
                preview = str(row.get("content")).strip()[:140]
                break
        if preview is None and (ordered[0].get("content") or "").strip():
            preview = str(ordered[0].get("content")).strip()[:140]
        return MemorySession(
            session_id=session_id,
            workspace_id=strawberry.ID(str(workspace_id)) if workspace_id else None,
            entry_count=len(entries),
            first_created_at=parse_datetime(ordered[0].get("created_at")),
            last_created_at=parse_datetime(ordered[-1].get("created_at")),
            agent_ids=agent_ids,
            preview=preview,
        )

    @strawberry.field
    async def entries(
        self,
        info: Info[GraphQLContext, None],
        first: int | None = None,
        after: str | None = None,
        last: int | None = None,
        before: str | None = None,
    ) -> MemoryEntryConnection:
        """Entries in this session, oldest first.

        The parent resolver already checked this session's
        workspace, so no second check here.
        """
        ctx = info.context
        rows = await memory_service.list_session_memory(
            ctx.db, str(self.session_id), limit=500
        )
        if self.workspace_id is not None:
            rows = [
                row
                for row in rows
                if str(row.get("workspace_id") or "") == str(self.workspace_id)
            ]
        return build_connection(
            MemoryEntryConnection,
            [MemoryEntry.from_row(row) for row in rows],
            len(rows),
            info,
            before=before,
            after=after,
            first=first,
            last=last,
        )


MemorySessionConnection = CountedConnection[MemorySession]
