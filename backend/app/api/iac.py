"""Infrastructure as Code API endpoints."""

import yaml
from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.api.deps import get_current_active_user
from app.api.workspaces import require_workspace_access
from app.core.database import get_db
from app.core.db import AnyDB
from app.core.enums import MembershipRole
from app.core.rows import UserRow
from app.services import iac_service

router = APIRouter(prefix="/workspaces/{workspace_id}/iac", tags=["iac"])


class IaCImport(BaseModel):
    manifest: dict = Field(..., description="IaC manifest to import")
    dry_run: bool = Field(False, description="Preview without importing")


@router.get("/export")
async def export_iac(
    workspace_id: str,
    format: str = "yaml",
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Export workspace resources as IaC manifest."""
    workspace = await require_workspace_access(db, current_user, workspace_id, required_scope="read")
    manifest = iac_service.export_workspace_as_iac(db, workspace["id"])
    
    if format == "json":
        return manifest
    
    # YAML format
    yaml_content = yaml.dump(manifest, default_flow_style=False, sort_keys=False)
    return Response(
        content=yaml_content,
        media_type="text/yaml",
        headers={"Content-Disposition": f"attachment; filename=agentos-{workspace['id'][:8]}.yaml"},
    )


@router.get("/export/json")
async def export_iac_json(
    workspace_id: str,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Export workspace resources as JSON IaC manifest."""
    workspace = await require_workspace_access(db, current_user, workspace_id, required_scope="read")
    return iac_service.export_workspace_as_iac(db, workspace["id"])


@router.post("/import")
async def import_iac(
    workspace_id: str,
    import_in: IaCImport,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Import an IaC manifest into a workspace."""
    workspace = await require_workspace_access(db, current_user, workspace_id, required_scope="admin", minimum_role=MembershipRole.ADMIN)
    return iac_service.import_iac_to_workspace(
        db, workspace["id"],
        manifest=import_in.manifest,
        dry_run=import_in.dry_run,
    )


@router.post("/import/yaml")
async def import_iac_yaml(
    workspace_id: str,
    dry_run: bool = False,
    body: str = Body(..., media_type="text/plain", description="Raw YAML IaC manifest"),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Import a YAML IaC manifest into a workspace."""
    workspace = await require_workspace_access(db, current_user, workspace_id, required_scope="admin", minimum_role=MembershipRole.ADMIN)
    try:
        manifest = yaml.safe_load(body)
    except yaml.YAMLError as e:
        raise HTTPException(status_code=400, detail=f"Invalid YAML: {str(e)}")
    if not isinstance(manifest, dict):
        raise HTTPException(status_code=400, detail="Invalid YAML: expected a mapping at the root")
    return iac_service.import_iac_to_workspace(db, workspace["id"], manifest=manifest, dry_run=dry_run)
