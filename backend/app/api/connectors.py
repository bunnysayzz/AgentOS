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
from app.services import connector_approval_service, connector_service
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

    A write action changes things outside AgentOS, so running one
    directly is Admin+ (or superuser). ``approved=true`` in the same
    request is not approval, it is the requester approving
    themselves, and it no longer opens the gate for members.
    Members run writes through an agent run instead, where the run
    parks and a different member approves it (solo-workspace
    fallback aside, see approval_service). Upstream failures come
    back as {ok: false, result: {error}} with HTTP 200; unknown
    connection/action and bad params are HTTP errors.
    """
    try:
        is_write = connector_service.action_is_write(
            db, str(workspace.id), connection_id, action_name
        )
        if is_write:
            from app.services import audit_service, workspace_service

            membership = await workspace_service.get_workspace_membership(
                db, str(current_user.id), str(workspace.id)
            )
            role = (membership or {}).get("role")
            if not current_user.get("is_superuser") and role not in ("admin", "owner"):
                audit_service.record_security_event(
                    db, "approval.self_approve_blocked",
                    user_id=str(current_user.id), workspace_id=str(workspace.id),
                    resource_type="connector_action",
                    resource_id=f"{connection_id}:{action_name}",
                    details={"surface": "connector_direct"},
                )
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=(
                        "This connector action writes outside AgentOS. "
                        "A workspace admin or owner runs it directly, "
                        "or run it through an agent so another member "
                        "can approve it. Confirming your own request "
                        "is not approval."
                    ),
                )
        result = await connector_service.run_action(
            db, str(workspace.id), connection_id, action_name, body.params
        )
        if is_write:
            from app.services import audit_service

            audit_service.record_security_event(
                db, "approval.connector_write_run",
                user_id=str(current_user.id), workspace_id=str(workspace.id),
                resource_type="connector_action",
                resource_id=f"{connection_id}:{action_name}",
                details={"ok": bool(result.get("ok"))},
            )
        return result
    except ConnectorError as exc:
        raise _raise(exc) from None


# ─── Write approvals (GraphQL-invoked writes park here) ─────

@router.get("/approvals")
async def list_connector_approvals(
    status_filter: str | None = None,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    db: AnyDB = Depends(get_db),
):
    """Pending/decided connector write requests (Member+)."""
    return {
        "approvals": connector_approval_service.list_approvals(
            db, str(workspace.id), status=status_filter
        )
    }


@router.post("/approvals/{approval_id}/approve")
async def approve_connector_write(
    approval_id: str,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    current_user: UserRow = Depends(get_current_active_user),
    db: AnyDB = Depends(get_db),
):
    """Approve and run the exact bound write once (Member+).

    Four-eyes: the requester cannot approve their own request when
    another eligible approver exists (solo fallback is audited).
    """
    try:
        return await connector_approval_service.decide(
            db, str(workspace.id), approval_id,
            approve=True, user_id=str(current_user.id),
        )
    except ConnectorError as exc:
        raise _raise(exc) from None


@router.post("/approvals/{approval_id}/reject")
async def reject_connector_write(
    approval_id: str,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    current_user: UserRow = Depends(get_current_active_user),
    db: AnyDB = Depends(get_db),
):
    """Reject a pending connector write; nothing runs (Member+)."""
    try:
        return await connector_approval_service.decide(
            db, str(workspace.id), approval_id,
            approve=False, user_id=str(current_user.id),
        )
    except ConnectorError as exc:
        raise _raise(exc) from None
