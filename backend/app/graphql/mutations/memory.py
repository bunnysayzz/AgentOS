"""Memory mutations (PR 8).

Same service functions, same checks, same roles as the REST
twins. Store and clear are member or above; consolidate is
admin, exactly as REST has it; delete needs a signed-in user
and, when the entry belongs to a workspace, a member-or-above
role on that workspace, which is stricter than REST (REST
deletes by id with no workspace check at all). The task asked
for member+ here, and the workspace check is how that floor is
enforced.
"""

import strawberry
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.mutations.common import (
    _not_found,
    build_input,
    map_service_error,
    require_signed_in,
    set_fields,
)
from app.graphql.mutations.inputs import MemoryEntryCreateInput
from app.graphql.types.memory import MemoryEntry
from app.schemas.memory import MemoryEntryCreate
from app.services import memory_service


@strawberry.type
class ClearSessionMemoryPayload:
    """Clear result: how many entries were removed, plus the session id."""

    success: bool
    deleted: int
    session_id: str


@strawberry.type
class ConsolidateMemoryPayload:
    """Consolidate result: entries removed and the summary entry, if one was made."""

    success: bool
    deleted: int
    summarized: int
    summary_entry_id: str | None


@strawberry.type
class DeleteMemoryEntryPayload:
    """Delete result: the entry as it was, plus a success flag."""

    success: bool
    memory_entry: MemoryEntry


async def resolve_store_memory(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    input: MemoryEntryCreateInput,
    agent_id: str | None = None,
) -> MemoryEntry:
    """Store a memory entry. REST twin: POST .../memory."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    body = build_input(MemoryEntryCreate, set_fields(input))
    try:
        row = await memory_service.create_entry(
            ctx.db,
            body,
            workspace_id=str(workspace["id"]),
            agent_id=agent_id,
        )
    except memory_service.MemoryError as exc:
        raise map_service_error(exc)
    return MemoryEntry.from_row(row)


async def resolve_clear_session_memory(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    session_id: str,
) -> ClearSessionMemoryPayload:
    """Delete all memory for a session. REST twin: DELETE .../memory/session/{session_id}."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    try:
        deleted = await memory_service.clear_session(
            ctx.db, str(session_id), workspace_id=str(workspace["id"])
        )
    except memory_service.MemoryError as exc:
        raise map_service_error(exc)
    return ClearSessionMemoryPayload(
        success=True, deleted=int(deleted), session_id=str(session_id)
    )


async def resolve_consolidate_memory(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    session_id: str | None = None,
    agent_id: str | None = None,
    max_entries: int = 50,
) -> ConsolidateMemoryPayload:
    """Summarize old memories into one summary entry. REST twin: POST .../memory/consolidate (Admin+)."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    try:
        if session_id:
            result = await memory_service.consolidate_session_memory(
                ctx.db,
                str(session_id),
                agent_id=agent_id,
                max_entries=max_entries,
                workspace_id=str(workspace["id"]),
            )
        else:
            result = await memory_service.consolidate_workspace_memory(
                ctx.db, str(workspace["id"]), max_entries=max_entries
            )
    except memory_service.MemoryError as exc:
        raise map_service_error(exc)
    return ConsolidateMemoryPayload(
        success=True,
        deleted=int(result.get("deleted") or 0),
        summarized=int(result.get("summarized") or 0),
        summary_entry_id=result.get("summary_entry_id"),
    )


async def resolve_delete_memory_entry(
    info: Info[GraphQLContext, None], id: str
) -> DeleteMemoryEntryPayload:
    """Delete one memory entry. REST twin: DELETE /memory/{entry_id}."""
    ctx = info.context
    require_signed_in(ctx)
    row = await memory_service.get_entry(ctx.db, str(id))
    if row is None:
        raise _not_found("Memory entry not found")
    entry_workspace_id = row.get("workspace_id")
    if entry_workspace_id:
        await require_workspace(ctx, str(entry_workspace_id), "write")
    await memory_service.delete_entry(ctx.db, row)
    return DeleteMemoryEntryPayload(success=True, memory_entry=MemoryEntry.from_row(row))
