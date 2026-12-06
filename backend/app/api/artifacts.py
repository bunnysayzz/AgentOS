"""Artifact Store API routes."""

from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from fastapi.responses import RedirectResponse, StreamingResponse

from app.core.db import FirestoreDB
from app.core.database import get_db
from app.api.workspaces import require_workspace_access, workspace_access
from app.schemas.artifact import ArtifactCreate, ArtifactUpdate, ArtifactResponse
from app.models.workspace import Workspace, MembershipRole
from app.services import artifact_service, object_storage
from app.services.artifact_service import ArtifactError

router = APIRouter(
    prefix="/workspaces/{workspace_id}/artifacts",
    tags=["Artifacts"],
)


def _to_response(artifact: dict) -> ArtifactResponse:
    """ArtifactResponse with the stored-bytes flag filled in: True only
    when real bytes were stored in an object backend (size + backend)."""
    resp = ArtifactResponse.model_validate(artifact)
    resp.storage_backend = artifact.get("storage_backend")
    resp.has_stored_bytes = bool(artifact.get("storage_backend")) and (artifact.get("size_bytes") or 0) > 0
    return resp


def _content_bytes(artifact_in: ArtifactCreate | ArtifactUpdate) -> bytes | None:
    """Bytes from the text content the create form accepts, if any."""
    meta = artifact_in.metadata or {}
    content = meta.get("content")
    if isinstance(content, str) and content:
        return content.encode("utf-8")
    return None


@router.get("", response_model=list[ArtifactResponse])
@router.get("/", response_model=list[ArtifactResponse])
async def list_artifacts(
    workspace: Workspace = Depends(workspace_access(allow_demo_read=True)),
    content_type: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    db: FirestoreDB = Depends(get_db),
):
    """List artifacts in a workspace, optionally filtered by content type."""
    artifacts, total = await artifact_service.list_workspace_artifacts(
        db, workspace.id, page=page, page_size=page_size, content_type=content_type
    )
    return [_to_response(a) for a in artifacts]


@router.post("", response_model=ArtifactResponse, status_code=status.HTTP_201_CREATED)
@router.post("/", response_model=ArtifactResponse, status_code=status.HTTP_201_CREATED)
async def create_artifact(
    artifact_in: ArtifactCreate,
    workspace: Workspace = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: FirestoreDB = Depends(get_db),
):
    """Register a new artifact. Text content in metadata is also stored
    as bytes in the configured object backend (local disk by default, any
    S3-compatible bucket when the operator picked one)."""
    try:
        artifact = await artifact_service.create_artifact(
            db, workspace.id, artifact_in, data=_content_bytes(artifact_in)
        )
    except ArtifactError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    except object_storage.StorageConfigError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    return _to_response(artifact)


@router.get("/{artifact_id}", response_model=ArtifactResponse)
async def get_artifact(
    artifact_id: UUID,
    workspace: Workspace = Depends(workspace_access(allow_demo_read=True)),
    db: FirestoreDB = Depends(get_db),
):
    """Get artifact metadata."""
    artifact = await artifact_service.get_artifact_by_id(db, artifact_id)
    if artifact is None or artifact.workspace_id != workspace.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Artifact not found")
    return _to_response(artifact)


@router.post("/{artifact_id}/upload", response_model=ArtifactResponse)
async def upload_artifact_bytes(
    artifact_id: UUID,
    file: UploadFile = File(...),
    workspace: Workspace = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: FirestoreDB = Depends(get_db),
):
    """Upload file bytes for an artifact (new version). Stored in the
    configured object backend: local disk by default, any S3-compatible
    bucket when the operator picked one. Binary files finally have a
    download, not just metadata."""
    artifact = await artifact_service.get_artifact_by_id(db, artifact_id)
    if artifact is None or artifact.workspace_id != workspace.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Artifact not found")
    data = await file.read()
    cap = object_storage.max_upload_bytes(db)
    if len(data) > cap:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"File is larger than the {cap // (1024 * 1024)} MB artifact cap.",
        )
    try:
        artifact = await artifact_service.update_artifact(
            db, artifact, ArtifactUpdate(), data=data
        )
    except ArtifactError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    except object_storage.StorageConfigError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    if file.content_type:
        artifact["content_type"] = file.content_type
        db.set(artifact_service.ARTIFACTS, artifact["id"], artifact)
    return _to_response(artifact)


@router.get("/{artifact_id}/download")
async def download_artifact_bytes(
    artifact_id: UUID,
    workspace: Workspace = Depends(workspace_access(allow_demo_read=True)),
    db: FirestoreDB = Depends(get_db),
):
    """Download an artifact's stored bytes. S3-backed artifacts redirect
    to a short-lived presigned URL (the browser never sees credentials);
    local files are streamed by the API. Artifacts registered without
    bytes honestly 404 instead of returning an empty file."""
    artifact = await artifact_service.get_artifact_by_id(db, artifact_id)
    if artifact is None or artifact.workspace_id != workspace.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Artifact not found")
    url = await artifact_service.artifact_download_url(db, artifact)
    if url:
        return RedirectResponse(url=url, status_code=status.HTTP_302_FOUND)
    data = await artifact_service.read_artifact_bytes(db, artifact)
    if data is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No stored bytes for this artifact. It was registered without content.",
        )
    return StreamingResponse(
        iter([data]),
        media_type=artifact.get("content_type") or "application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{artifact.get("name")}"'},
    )


@router.patch("/{artifact_id}", response_model=ArtifactResponse)
async def update_artifact(
    artifact_id: UUID,
    artifact_in: ArtifactUpdate,
    workspace: Workspace = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: FirestoreDB = Depends(get_db),
):
    """Update artifact metadata."""
    artifact = await artifact_service.get_artifact_by_id(db, artifact_id)
    if artifact is None or artifact.workspace_id != workspace.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Artifact not found")

    try:
        artifact = await artifact_service.update_artifact(
            db, artifact, artifact_in, data=_content_bytes(artifact_in)
        )
    except ArtifactError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    except object_storage.StorageConfigError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    return _to_response(artifact)


@router.delete("/{artifact_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_artifact(
    artifact_id: UUID,
    workspace: Workspace = Depends(workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: FirestoreDB = Depends(get_db),
):
    """Soft-delete an artifact."""
    artifact = await artifact_service.get_artifact_by_id(db, artifact_id)
    if artifact is None or artifact.workspace_id != workspace.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Artifact not found")
    await artifact_service.delete_artifact(db, artifact)
    return None
