"""Workspace provider overrides - a workspace brings its own LLM key.

Instance provider configs live in ``provider_configs`` and apply to every
workspace. An override here (``workspace_provider_configs``) holds an
encrypted key, base URL and default model for one provider in one
workspace only, and the gateway resolves it first whenever a
workspace_id is in play. Reads need a workspace member; writes and
deletes need Admin+. Keys are never returned: list/get responses carry
the provider, base URL, model and test state only.
"""

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from app.api.workspaces import workspace_access
from app.core.database import get_db
from app.core.db import FirestoreDB
from app.models.mcp import LLMProvider
from app.models.workspace import MembershipRole, Workspace
from app.schemas.mcp import FetchModelsRequest, ProviderConfigCreate, ProviderModelsResponse
from app.services import provider_service

router = APIRouter(prefix="/workspaces/{workspace_id}/providers", tags=["workspace-providers"])


class WorkspaceProviderOverrideResponse(BaseModel):
    workspace_id: str
    provider: str
    base_url: str | None = None
    default_model: str | None = None
    display_name: str | None = None
    key_hint: str | None = None
    is_active: bool = True
    last_tested_at: str | None = None
    last_error: str | None = None


@router.get("", response_model=list[WorkspaceProviderOverrideResponse])
async def list_workspace_providers(
    workspace: Workspace = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: FirestoreDB = Depends(get_db),
):
    """List this workspace's provider overrides (keys never returned)."""
    return await provider_service.list_workspace_provider_configs(db, str(workspace.id))


@router.get("/{provider}", response_model=WorkspaceProviderOverrideResponse)
async def get_workspace_provider(
    provider: LLMProvider,
    workspace: Workspace = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: FirestoreDB = Depends(get_db),
):
    """Get one workspace provider override."""
    row = await provider_service.get_workspace_provider_config(db, str(workspace.id), provider)
    if row is None:
        raise HTTPException(status_code=404, detail="No workspace override set for this provider")
    return provider_service._public_ws_config(row)


@router.put("/{provider}", response_model=WorkspaceProviderOverrideResponse)
async def upsert_workspace_provider(
    provider: LLMProvider,
    config_in: ProviderConfigCreate,
    workspace: Workspace = Depends(workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: FirestoreDB = Depends(get_db),
):
    """Set or replace a workspace provider override (key stored encrypted)."""
    if config_in.provider != provider:
        raise HTTPException(
            status_code=400,
            detail="Provider in the URL and in the body do not match",
        )
    try:
        return await provider_service.upsert_workspace_provider_config(
            db, str(workspace.id), config_in
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/{provider}/fetch-models", response_model=ProviderModelsResponse)
async def fetch_workspace_provider_models(
    provider: LLMProvider,
    body: FetchModelsRequest | None = None,
    workspace: Workspace = Depends(workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: FirestoreDB = Depends(get_db),
):
    """Fetch the live model list for a workspace override (or a
    not-yet-saved base URL + key from the body)."""
    try:
        models = await provider_service.fetch_provider_models(
            db,
            provider,
            api_key=(body.api_key if body else None),
            base_url=(body.base_url if body else None),
            workspace_id=str(workspace.id),
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return ProviderModelsResponse(provider=provider, models=models)


@router.delete("/{provider}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_workspace_provider(
    provider: LLMProvider,
    workspace: Workspace = Depends(workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: FirestoreDB = Depends(get_db),
):
    """Delete a workspace provider override (instance default applies again)."""
    deleted = await provider_service.delete_workspace_provider_config(
        db, str(workspace.id), provider
    )
    if not deleted:
        raise HTTPException(status_code=404, detail="No workspace override set for this provider")


@router.post("/{provider}/test")
async def test_workspace_provider(
    provider: LLMProvider,
    workspace: Workspace = Depends(workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: FirestoreDB = Depends(get_db),
):
    """Test a workspace override's key against the provider."""
    success, message = await provider_service.test_workspace_provider_connection(
        db, str(workspace.id), provider
    )
    return {"provider": provider.value, "success": success, "message": message}
