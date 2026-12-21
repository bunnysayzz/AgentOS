"""Trash API: soft-deleted agents, workflows, prompts and tools.

Admin only, same bar as deleting them in the first place. Restore and
permanent delete are audit logged. There is no auto-purge: items stay
in trash until restored, permanently deleted, or the workspace or
account goes away.
"""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status

from app.api.deps import get_current_active_user
from app.api.workspaces import workspace_access
from app.core.database import get_db
from app.core.db import AnyDB
from app.core.enums import MembershipRole
from app.core.rows import UserRow, WorkspaceRow
from app.services import audit_service, trash_service

router = APIRouter(prefix="/workspaces/{workspace_id}/trash", tags=["Trash"])


@router.get("")
@router.get("/")
async def list_trash(
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.ADMIN)
    ),
    db: AnyDB = Depends(get_db),
):
    return {
        "items": trash_service.list_trash(db, str(workspace.id)),
        "retention": (
            "Items stay in trash until you restore them, permanently "
            "delete them, or delete the workspace or account. "
            "Nothing is auto-deleted."
        ),
    }


@router.post("/{item_type}/{item_id}/restore")
async def restore_trash_item(
    item_type: str,
    item_id: UUID,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.ADMIN)
    ),
    current_user: UserRow = Depends(get_current_active_user),
    db: AnyDB = Depends(get_db),
):
    try:
        item = trash_service.restore_item(db, str(workspace.id), item_type, str(item_id))
    except trash_service.TrashError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    audit_service.record_security_event(
        db,
        "trash.restore",
        user_id=str(current_user.id),
        workspace_id=str(workspace.id),
        resource_type=item_type,
        resource_id=str(item_id),
        details={"name": item["name"]},
    )
    return {"restored": True, "item": item}


@router.delete("/{item_type}/{item_id}", status_code=status.HTTP_200_OK)
async def purge_trash_item(
    item_type: str,
    item_id: UUID,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.ADMIN)
    ),
    current_user: UserRow = Depends(get_current_active_user),
    db: AnyDB = Depends(get_db),
):
    try:
        item = trash_service.purge_item(db, str(workspace.id), item_type, str(item_id))
    except trash_service.TrashError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    audit_service.record_security_event(
        db,
        "trash.purge",
        user_id=str(current_user.id),
        workspace_id=str(workspace.id),
        resource_type=item_type,
        resource_id=str(item_id),
        details={"name": item["name"]},
    )
    return {"purged": True, "item": item}
