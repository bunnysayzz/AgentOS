"""Memory queries (PR 6).

Each resolver calls the same service function its REST twin calls,
with the same workspace check through ``require_workspace`` from
``context.py``. No business logic lives in resolvers. The memory
lists are not page based in the service (they take a limit), so the
resolvers fetch up to the REST ceiling and slice the connection
from the fetched rows, with ``totalCount`` over what was fetched.
"""

from graphql import GraphQLError
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.pagination import build_connection
from app.graphql.types.memory import (
    MemoryEntry,
    MemoryEntryConnection,
    MemorySession,
    MemorySessionConnection,
)
from app.services import memory_service

_MEMORY_FETCH_LIMIT = 200


def _not_found(detail: str = "Memory entry not found") -> GraphQLError:
    return GraphQLError(detail, extensions={"code": "NOT_FOUND"})


async def resolve_memory_entries(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    agent_id: str | None = None,
    memory_type: str | None = None,
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> MemoryEntryConnection:
    """Memory entries in a workspace. REST twin: GET .../memory."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "read")
    rows = await memory_service.list_workspace_memory(
        ctx.db,
        str(workspace["id"]),
        agent_id=agent_id,
        memory_type=memory_type,
        limit=_MEMORY_FETCH_LIMIT,
    )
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


async def resolve_memory_sessions(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> MemorySessionConnection:
    """Session summaries for a workspace. REST twin: GET .../memory/sessions."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "read")
    rows = await memory_service.list_workspace_sessions(
        ctx.db, str(workspace["id"]), limit=_MEMORY_FETCH_LIMIT
    )
    return build_connection(
        MemorySessionConnection,
        [
            MemorySession.from_summary(row, workspace_id=str(workspace["id"]))
            for row in rows
        ],
        len(rows),
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )


async def resolve_memory_session(
    info: Info[GraphQLContext, None], workspace_id: str, session_id: str
) -> MemorySession:
    """One session, summarised from its entries.

    REST twin: GET .../memory/sessions/{session_id}, which returns
    the session's entries. The GraphQL shape is the same summary
    the sessions list returns, and the entries ride on the nested
    ``entries`` field.
    """
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "read")
    rows = await memory_service.list_session_memory(ctx.db, str(session_id))
    rows = [
        row
        for row in rows
        if str(row.get("workspace_id") or "") == str(workspace["id"])
    ]
    session = MemorySession.from_entries(
        rows, str(session_id), workspace_id=str(workspace["id"])
    )
    if session is None:
        raise _not_found("Memory session not found")
    return session


async def resolve_search_memory(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    query: str,
    agent_id: str | None = None,
    memory_type: str | None = None,
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> MemoryEntryConnection:
    """Search memory entries by keyword. REST twin: GET .../memory/search."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "read")
    rows = await memory_service.search_memory(
        ctx.db,
        query,
        workspace_id=str(workspace["id"]),
        agent_id=agent_id,
        memory_type=memory_type,
        limit=100,
    )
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


async def resolve_memory_entry(
    info: Info[GraphQLContext, None], workspace_id: str, entry_id: str
) -> MemoryEntry:
    """One memory entry. REST twin: GET /memory/{entry_id}.

    The workspace must be readable and the entry must belong to it,
    so an entry id never leaks across workspaces.
    """
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "read")
    row = await memory_service.get_entry(ctx.db, str(entry_id))
    if row is None or str(row.get("workspace_id") or "") != str(workspace["id"]):
        raise _not_found()
    return MemoryEntry.from_row(row)
