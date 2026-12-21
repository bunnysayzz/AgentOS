"""Custom MCP servers API - add any MCP server by URL.

Workspace routes: any member can list and test; Admin+ can add, edit,
enable/disable and delete. Guests may list and read servers on the
public demo workspace only (it carries one disabled example server),
and instance-level servers are never included in that guest read.
Instance routes (``/mcp/servers``) are superuser-only. Auth tokens and
header values are never returned: only names, test state and the tool
list come back.
"""

from fastapi import APIRouter, Depends, HTTPException, status

from app.api.deps import require_superuser
from app.api.workspaces import require_workspace_access, workspace_access
from app.core.database import get_db
from app.core.db import AnyDB
from app.core.enums import MembershipRole
from app.core.rows import WorkspaceRow
from app.schemas.mcp import (
    CustomMCPServerCreate,
    CustomMCPServerResponse,
    CustomMCPServerTestResult,
    CustomMCPServerUpdate,
)
from app.services import custom_mcp_service

router = APIRouter(tags=["Custom MCP Servers"])
workspace_router = APIRouter(prefix="/workspaces/{workspace_id}/mcp-servers", tags=["Custom MCP Servers"])
instance_router = APIRouter(prefix="/mcp/servers", tags=["Custom MCP Servers"])


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="MCP server not found")


async def _get_owned_server(
    db: AnyDB, workspace_id: str, server_id: str
) -> dict:
    server = await custom_mcp_service.get_custom_mcp_server(db, server_id)
    if server is None or str(server.get("workspace_id") or "") != str(workspace_id):
        raise _not_found()
    return server


# ─── Workspace routes ────────────────────────────────────


@workspace_router.get("", response_model=list[CustomMCPServerResponse])
async def list_workspace_mcp_servers(
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    db: AnyDB = Depends(get_db),
):
    """List this workspace's custom MCP servers (keys never returned).

    Guests read the public demo workspace only, and instance-level
    servers are operator configuration, so they are left out of the
    demo read entirely.
    """
    return await custom_mcp_service.list_custom_mcp_servers(
        db, str(workspace.id), include_instance=not bool(workspace.get('is_demo'))
    )


@workspace_router.post("", response_model=CustomMCPServerResponse, status_code=status.HTTP_201_CREATED)
async def create_workspace_mcp_server(
    data_in: CustomMCPServerCreate,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: AnyDB = Depends(get_db),
):
    """Add a custom MCP server. The connection is tested at add time and
    the result rides on the response (``last_error`` / ``tool_count``):
    a bad URL or key fails loudly here, not at first chat."""
    try:
        server, _result = await custom_mcp_service.create_custom_mcp_server(
            db, str(workspace.id), data_in
        )
    except custom_mcp_service.CustomMCPError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    return server


@workspace_router.post("/verify", response_model=CustomMCPServerTestResult)
async def verify_workspace_mcp_server(
    data_in: CustomMCPServerCreate,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: AnyDB = Depends(get_db),
):
    """Verify Connection before saving: handshake + tool discovery on the
    config as typed, nothing stored. Save stays available afterwards."""
    try:
        return await custom_mcp_service.verify_custom_mcp_server(
            db, str(workspace.id), data_in
        )
    except custom_mcp_service.CustomMCPError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)


@workspace_router.get("/{server_id}", response_model=CustomMCPServerResponse)
async def get_workspace_mcp_server(
    server_id: str,
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    db: AnyDB = Depends(get_db),
):
    """Get one workspace MCP server."""
    return await _get_owned_server(db, str(workspace.id), server_id)


@workspace_router.patch("/{server_id}", response_model=CustomMCPServerResponse)
async def update_workspace_mcp_server(
    server_id: str,
    data_in: CustomMCPServerUpdate,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: AnyDB = Depends(get_db),
):
    """Edit a workspace MCP server (URL/auth changes re-run the test)."""
    server = await _get_owned_server(db, str(workspace.id), server_id)
    try:
        updated, _result = await custom_mcp_service.update_custom_mcp_server(
            db, server, data_in
        )
    except custom_mcp_service.CustomMCPError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    return updated


@workspace_router.delete("/{server_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_workspace_mcp_server(
    server_id: str,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: AnyDB = Depends(get_db),
):
    """Delete a workspace MCP server."""
    server = await _get_owned_server(db, str(workspace.id), server_id)
    await custom_mcp_service.delete_custom_mcp_server(db, server)
    return None


@workspace_router.post("/{server_id}/test", response_model=CustomMCPServerTestResult)
async def test_workspace_mcp_server(
    server_id: str,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: AnyDB = Depends(get_db),
):
    """Re-run initialize + tools/list against a workspace MCP server."""
    server = await _get_owned_server(db, str(workspace.id), server_id)
    return await custom_mcp_service.test_custom_mcp_server(db, server)


@workspace_router.post("/{server_id}/refresh")
async def refresh_workspace_mcp_server(
    server_id: str,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: AnyDB = Depends(get_db),
):
    """Re-list a server's tools now and store the diff.

    Returns {server_id, added, removed, changed, tools, error,
    refreshed}. A failed probe keeps the old snapshot and reports the
    error instead of wiping the tool list. True push notifications
    (tools/list_changed) need the MCP SDK client, so this endpoint
    plus the 15-minute run-start re-list is the refresh path today.
    """
    server = await _get_owned_server(db, str(workspace.id), server_id)
    return await custom_mcp_service.refresh_server_tools(db, server, force=True)


@workspace_router.post("/{server_id}/enable", response_model=CustomMCPServerResponse)
async def enable_workspace_mcp_server(
    server_id: str,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: AnyDB = Depends(get_db),
):
    """Enable a workspace MCP server (its tools reach agents again)."""
    server = await _get_owned_server(db, str(workspace.id), server_id)
    return await custom_mcp_service.set_custom_mcp_server_enabled(db, server, True)


@workspace_router.post("/{server_id}/disable", response_model=CustomMCPServerResponse)
async def disable_workspace_mcp_server(
    server_id: str,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: AnyDB = Depends(get_db),
):
    """Disable a workspace MCP server (its tools stop reaching agents)."""
    server = await _get_owned_server(db, str(workspace.id), server_id)
    return await custom_mcp_service.set_custom_mcp_server_enabled(db, server, False)


# ─── Instance routes (superuser) ─────────────────────────


@instance_router.get("", response_model=list[CustomMCPServerResponse])
async def list_instance_mcp_servers(
    db: AnyDB = Depends(get_db),
    _admin: dict = Depends(require_superuser),
):
    """List instance-level MCP servers (superuser only)."""
    return await custom_mcp_service.list_instance_mcp_servers(db)


@instance_router.post("", response_model=CustomMCPServerResponse, status_code=status.HTTP_201_CREATED)
async def create_instance_mcp_server(
    data_in: CustomMCPServerCreate,
    db: AnyDB = Depends(get_db),
    _admin: dict = Depends(require_superuser),
):
    """Add an instance-level MCP server (superuser only)."""
    try:
        server, _result = await custom_mcp_service.create_custom_mcp_server(
            db, None, data_in
        )
    except custom_mcp_service.CustomMCPError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    return server


@instance_router.post("/verify", response_model=CustomMCPServerTestResult)
async def verify_instance_mcp_server(
    data_in: CustomMCPServerCreate,
    db: AnyDB = Depends(get_db),
    _admin: dict = Depends(require_superuser),
):
    """Verify Connection before saving an instance-level server."""
    try:
        return await custom_mcp_service.verify_custom_mcp_server(db, None, data_in)
    except custom_mcp_service.CustomMCPError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)


@instance_router.get("/{server_id}", response_model=CustomMCPServerResponse)
async def get_instance_mcp_server(
    server_id: str,
    db: AnyDB = Depends(get_db),
    _admin: dict = Depends(require_superuser),
):
    """Get one instance-level MCP server."""
    server = await custom_mcp_service.get_custom_mcp_server(db, server_id)
    if server is None or server.get("workspace_id") is not None:
        raise _not_found()
    return server


@instance_router.patch("/{server_id}", response_model=CustomMCPServerResponse)
async def update_instance_mcp_server(
    server_id: str,
    data_in: CustomMCPServerUpdate,
    db: AnyDB = Depends(get_db),
    _admin: dict = Depends(require_superuser),
):
    """Edit an instance-level MCP server."""
    server = await custom_mcp_service.get_custom_mcp_server(db, server_id)
    if server is None or server.get("workspace_id") is not None:
        raise _not_found()
    try:
        updated, _result = await custom_mcp_service.update_custom_mcp_server(
            db, server, data_in
        )
    except custom_mcp_service.CustomMCPError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    return updated


@instance_router.delete("/{server_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_instance_mcp_server(
    server_id: str,
    db: AnyDB = Depends(get_db),
    _admin: dict = Depends(require_superuser),
):
    """Delete an instance-level MCP server."""
    server = await custom_mcp_service.get_custom_mcp_server(db, server_id)
    if server is None or server.get("workspace_id") is not None:
        raise _not_found()
    await custom_mcp_service.delete_custom_mcp_server(db, server)
    return None


@instance_router.post("/{server_id}/test", response_model=CustomMCPServerTestResult)
async def test_instance_mcp_server(
    server_id: str,
    db: AnyDB = Depends(get_db),
    _admin: dict = Depends(require_superuser),
):
    """Re-run initialize + tools/list against an instance MCP server."""
    server = await custom_mcp_service.get_custom_mcp_server(db, server_id)
    if server is None or server.get("workspace_id") is not None:
        raise _not_found()
    return await custom_mcp_service.test_custom_mcp_server(db, server)


@instance_router.post("/{server_id}/refresh")
async def refresh_instance_mcp_server(
    server_id: str,
    db: AnyDB = Depends(get_db),
    _admin: dict = Depends(require_superuser),
):
    """Re-list an instance MCP server's tools now and store the diff."""
    server = await custom_mcp_service.get_custom_mcp_server(db, server_id)
    if server is None or server.get("workspace_id") is not None:
        raise _not_found()
    return await custom_mcp_service.refresh_server_tools(db, server, force=True)


# The aggregate router includes both; api/__init__ includes this one.
router.include_router(workspace_router)
router.include_router(instance_router)
