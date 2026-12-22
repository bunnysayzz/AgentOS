"""Memory Engine API routes."""

from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status

from app.api.deps import get_current_active_user
from app.api.workspaces import require_workspace_access, workspace_access
from app.core.database import get_db
from app.core.db import AnyDB
from app.core.enums import MembershipRole
from app.core.rows import UserRow, WorkspaceRow
from app.schemas.memory import (
    MemoryEntryCreate,
    MemoryEntryResponse,
    MemoryEntryUpdate,
    MemorySessionSummary,
)
from app.services import memory_service

router = APIRouter(tags=["Memory"])


@router.get(
    "/workspaces/{workspace_id}/memory",
    response_model=list[MemoryEntryResponse],
)
async def list_memory(
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    agent_id: UUID | None = Query(None),
    memory_type: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    db: AnyDB = Depends(get_db),
):
    """List memory entries in a workspace."""
    entries = await memory_service.list_workspace_memory(
        db, workspace.id, agent_id=agent_id, memory_type=memory_type, limit=limit
    )
    return [MemoryEntryResponse.model_validate(e) for e in entries]


@router.post(
    "/workspaces/{workspace_id}/memory",
    response_model=MemoryEntryResponse,
    status_code=status.HTTP_201_CREATED,
)
async def store_memory(
    entry_in: MemoryEntryCreate,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    agent_id: UUID | None = Query(None),
    db: AnyDB = Depends(get_db),
):
    """Store a memory entry (Member+)."""
    entry = await memory_service.create_entry(
        db, entry_in, workspace_id=workspace.id, agent_id=agent_id
    )
    return MemoryEntryResponse.model_validate(entry)


@router.get(
    "/workspaces/{workspace_id}/memory/sessions",
    response_model=list[MemorySessionSummary],
)
async def list_memory_sessions(
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    limit: int = Query(50, ge=1, le=200),
    db: AnyDB = Depends(get_db),
):
    """List session summaries for a workspace.

    The UI shows this list so users can pick a session instead of
    pasting an ID they were never shown.
    """
    summaries = await memory_service.list_workspace_sessions(db, workspace.id, limit=limit)
    return [MemorySessionSummary.model_validate(s) for s in summaries]


@router.get(
    "/workspaces/{workspace_id}/memory/sessions/{session_id}",
    response_model=list[MemoryEntryResponse],
)
async def get_session_memory(
    session_id: str,
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    agent_id: UUID | None = Query(None),
    db: AnyDB = Depends(get_db),
):
    """Get all memory for a conversation session."""
    entries = await memory_service.list_session_memory(
        db, session_id, agent_id=agent_id, workspace_id=workspace.id
    )
    return [MemoryEntryResponse.model_validate(e) for e in entries]


@router.get(
    "/workspaces/{workspace_id}/memory/search",
    response_model=list[MemoryEntryResponse],
)
async def search_memory(
    q: str = Query(..., min_length=1),
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    agent_id: UUID | None = Query(None),
    memory_type: str | None = Query(None),
    limit: int = Query(10, ge=1, le=100),
    as_of: str | None = Query(None),
    include_superseded: bool = Query(False),
    db: AnyDB = Depends(get_db),
):
    """Search memory by keyword. Current facts only by default;
    as_of asks what was true at that instant."""
    entries = await memory_service.search_memory(
        db, q, workspace_id=workspace.id, agent_id=agent_id,
        memory_type=memory_type, limit=limit,
        as_of=as_of, include_superseded=include_superseded,
    )
    return [MemoryEntryResponse.model_validate(e) for e in entries]


@router.post(
    "/workspaces/{workspace_id}/memory/{entry_id}/supersede",
    response_model=MemoryEntryResponse,
    status_code=status.HTTP_201_CREATED,
)
async def supersede_memory_entry(
    entry_id: UUID,
    payload: dict = Body(...),
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    db: AnyDB = Depends(get_db),
):
    """Replace a fact with a newer one. The old entry stays as
    history with valid_to set; search stops returning it."""
    entry = await memory_service.get_entry(db, entry_id)
    if entry is None or str(entry.get("workspace_id") or "") != str(workspace.id):
        raise HTTPException(status_code=404, detail="Memory entry not found")
    try:
        new_entry = await memory_service.supersede_entry(
            db, entry, str(payload.get("content") or "")
        )
    except memory_service.MemoryError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    return MemoryEntryResponse.model_validate(new_entry)


@router.delete(
    "/workspaces/{workspace_id}/memory/sessions/{session_id}",
    status_code=status.HTTP_200_OK,
)
async def clear_session_memory(
    session_id: str,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    """Clear all memory for a session (Member+)."""
    count = await memory_service.clear_session(db, session_id, workspace_id=workspace.id)
    return {"deleted": count, "session_id": session_id}


@router.post(
    "/workspaces/{workspace_id}/memory/consolidate",
    status_code=status.HTTP_200_OK,
)
async def consolidate_memory(
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.ADMIN)),
    session_id: str | None = Query(None),
    agent_id: UUID | None = Query(None),
    max_entries: int = Query(50, ge=10, le=1000),
    db: AnyDB = Depends(get_db),
):
    """Consolidate memory (Admin+).

    Old entries past ``max_entries`` are summarised into one summary
    entry via the configured provider first, then pruned. When no
    provider is available the overflow is still pruned and
    ``summarized`` comes back False: the response says what actually
    happened instead of claiming a summary was made.
    """
    if session_id:
        result = await memory_service.consolidate_session_memory(
            db, session_id, agent_id=agent_id, max_entries=max_entries,
            workspace_id=workspace.id,
        )
    else:
        result = await memory_service.consolidate_workspace_memory(
            db, workspace.id, max_entries=max_entries
        )
    return {"consolidated": result["deleted"], **result}


@router.get(
    "/memory/{entry_id}",
    response_model=MemoryEntryResponse,
)
async def get_memory_entry(
    entry_id: UUID,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Get a specific memory entry.

    The entry's own workspace gates the read: without the membership
    check any signed-in user could read any other user's entry by id.
    A non-member gets the same 404 as a missing entry, so the check
    never confirms whether the id exists.
    """
    entry = await memory_service.get_entry(db, entry_id)
    if entry is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Memory entry not found")
    await _require_entry_workspace_access(db, current_user, entry)
    return MemoryEntryResponse.model_validate(entry)


@router.patch(
    "/memory/{entry_id}",
    response_model=MemoryEntryResponse,
)
async def update_memory_entry(
    entry_id: UUID,
    body: MemoryEntryUpdate,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Edit or pin a memory entry (workspace Member+).

    Visible, editable memory: the user corrects a wrong fact or pins
    a constraint so consolidation can never summarise it away.
    """
    entry = await memory_service.get_entry(db, entry_id)
    if entry is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Memory entry not found")
    await _require_entry_workspace_access(
        db, current_user, entry, minimum_role=MembershipRole.MEMBER
    )
    updated = await memory_service.update_entry(
        db, entry, body.model_dump(exclude_unset=True)
    )
    return MemoryEntryResponse.model_validate(updated)


@router.delete(
    "/memory/{entry_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_memory_entry(
    entry_id: UUID,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Delete a specific memory entry (workspace Member+)."""
    entry = await memory_service.get_entry(db, entry_id)
    if entry is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Memory entry not found")
    await _require_entry_workspace_access(
        db, current_user, entry, minimum_role=MembershipRole.MEMBER
    )
    await memory_service.delete_entry(db, entry)
    return None


async def _require_entry_workspace_access(
    db: AnyDB,
    current_user: UserRow,
    entry: dict,
    minimum_role: MembershipRole | None = None,
) -> None:
    """Membership check for a by-id memory entry.

    Maps a denied or missing workspace to 404: the by-id endpoints
    must not confirm an entry exists to someone who cannot see its
    workspace. Entries with no workspace stamped fail closed.
    """
    workspace_id = entry.get("workspace_id")
    if not workspace_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Memory entry not found")
    try:
        await require_workspace_access(
            db, current_user, str(workspace_id), minimum_role=minimum_role
        )
    except HTTPException as exc:
        if exc.status_code in (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Memory entry not found"
            ) from exc
        raise
