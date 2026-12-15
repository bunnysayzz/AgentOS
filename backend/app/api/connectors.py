"""Connector routes: catalog, connect, disconnect, test, actions.

Workspace membership follows the other workspace surfaces:
catalog is member-readable and, like agents/tools, guest-readable
on the public demo workspace (the page shows guests the catalog
with a sign-in link instead of a connect button; the catalog never
carries credentials). Connecting/disconnecting (credential
handling) is Admin+, testing and running an action is Member+;
guests never reach those routes.
"""

from fastapi import APIRouter, Depends, HTTPException, status

from app.api.deps import get_current_active_user
from app.api.workspaces import workspace_access
from app.core.database import get_db
from app.core.db import AnyDB
from app.core.enums import MembershipRole
from app.core.rows import UserRow, WorkspaceRow
from app.schemas.connector import (
    ActionRequest,
    ActionResponse,
    ConnectRequest,
    ConnectionResponse,
    TestResponse,
)
from app.services import connector_service
from app.services.connectors.sdk import ConnectorError

router = APIRouter(
    prefix="/workspaces/{workspace_id}/connectors",
    tags=["Connectors"],
)


def _raise(exc: ConnectorError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.message)


@router.get("")
@router.get("/")
async def list_connectors(
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    db: AnyDB = Depends(get_db),
):
    """Connector catalog with this workspace's connections.

    Guests may read it on the public demo workspace only; a
    signed-in caller gets 404 there, same as the other demo reads.
    """
    return connector_service.catalog(db, str(workspace.id))


@router.post(
    "/{connector_id}/connect",
    response_model=ConnectionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def connect_connector(
    connector_id: str,
    body: ConnectRequest,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.ADMIN)
    ),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Connect a connector (Admin+). Credentials are encrypted at
    rest and never returned; one agent tool per action is created."""
    try:
        connection = await connector_service.connect(
            db,
            str(workspace.id),
            connector_id,
            body.credentials,
            name=body.name,
            user_id=str(current_user.id),
        )
    except ConnectorError as exc:
        raise _raise(exc) from None
    return ConnectionResponse(**connection)


@router.delete("/connections/{connection_id}")
async def disconnect_connector(
    connection_id: str,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.ADMIN)
    ),
    db: AnyDB = Depends(get_db),
):
    """Disconnect (Admin+): removes the action tools and wipes the
    stored credentials."""
    try:
        return await connector_service.disconnect(
            db, str(workspace.id), connection_id
        )
    except ConnectorError as exc:
        raise _raise(exc) from None


@router.post("/connections/{connection_id}/test", response_model=TestResponse)
async def test_connection(
    connection_id: str,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    db: AnyDB = Depends(get_db),
):
    """Probe the connection with its stored credentials (Member+)."""
    try:
        return await connector_service.test_connection(
            db, str(workspace.id), connection_id
        )
    except ConnectorError as exc:
        raise _raise(exc) from None


@router.post(
    "/connections/{connection_id}/actions/{action_name}",
    response_model=ActionResponse,
)
async def run_action(
    connection_id: str,
    action_name: str,
    body: ActionRequest,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Run one connector action (Member+).

    A write action run directly by a member needs explicit approval
    (approved=true after a confirm), same gate agent runs park on.
    Admins and owners run writes directly. Upstream failures come
    back as {ok: false, result: {error}} with HTTP 200; unknown
    connection/action and bad params are HTTP errors.
    """
    try:
        if not body.approved and connector_service.action_is_write(
            db, str(workspace.id), connection_id, action_name
        ):
            from app.services import workspace_service

            membership = await workspace_service.get_workspace_membership(
                db, str(current_user.id), str(workspace.id)
            )
            role = (membership or {}).get("role")
            if not current_user.get("is_superuser") and role not in ("admin", "owner"):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=(
                        "This connector action writes outside AgentOS. "
                        "Confirm the approval to run it."
                    ),
                )
        return await connector_service.run_action(
            db, str(workspace.id), connection_id, action_name, body.params
        )
    except ConnectorError as exc:
        raise _raise(exc) from None
