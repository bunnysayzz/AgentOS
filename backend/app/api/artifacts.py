"""Artifact Store API routes."""

from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from fastapi.responses import RedirectResponse, StreamingResponse

from app.api.workspaces import require_workspace_access, workspace_access
from app.core.database import get_db
from app.core.db import AnyDB
from app.core.enums import MembershipRole
from app.core.rows import WorkspaceRow
from app.schemas.artifact import ArtifactCreate, ArtifactResponse, ArtifactUpdate
from app.services import artifact_service, object_storage
from app.services.artifact_service import ArtifactError

router = APIRouter(
    prefix="/workspaces/{workspace_id}/artifacts",
    tags=["Artifacts"],
)

# Types that execute or render as active content on our origin.
# Downloads of these are forced to octet-stream + attachment.
_ACTIVE_CONTENT_TYPES = {
    "text/html", "application/xhtml+xml", "image/svg+xml",
    "text/javascript", "application/javascript", "text/x-html",
}


def _safe_content_type(value: str | None) -> str:
    media = (value or "").split(";")[0].strip().lower()
    if not media or "/" not in media or media in _ACTIVE_CONTENT_TYPES:
        return "application/octet-stream"
    return media


def _safe_filename(name: str | None) -> str:
    cleaned = "".join(
        c if c.isalnum() or c in "._-" else "_" for c in (name or "artifact")
    ).strip("._") or "artifact"
    return cleaned[:128]


def _to_response(artifact: dict) -> ArtifactResponse:
    """ArtifactResponse with the stored-bytes flag filled in: True only
    when real bytes were stored in an object backend (size + backend)."""
    # Heal the display type for rows stored before the extension
    # rule (#494): a .pdf row reading text/plain is wrong on screen
    # and on download, without rewriting the stored row here.
    artifact = {
        **artifact,
        "content_type": artifact_service.infer_content_type(
            artifact.get("name"), artifact.get("content_type")
        ),
    }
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
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    content_type: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=100),
    db: AnyDB = Depends(get_db),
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
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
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
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    db: AnyDB = Depends(get_db),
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
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    """Upload file bytes for an artifact (new version). Stored in the
    configured object backend: local disk by default, any S3-compatible
    bucket when the operator picked one. Binary files finally have a
    download, not just metadata."""
    artifact = await artifact_service.get_artifact_by_id(db, artifact_id)
    if artifact is None or artifact.workspace_id != workspace.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Artifact not found")
    # Stream with the cap enforced as bytes arrive: reading the
    # whole upload first would let an oversized file exhaust
    # memory before the size check ever runs.
    cap = object_storage.max_upload_bytes(db)
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > cap:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=f"File is larger than the {cap // (1024 * 1024)} MB artifact cap.",
            )
        chunks.append(chunk)
    data = b"".join(chunks)
    try:
        artifact = await artifact_service.update_artifact(
            db, artifact, ArtifactUpdate(), data=data
        )
    except ArtifactError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    except object_storage.StorageConfigError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    if file.content_type:
        artifact["content_type"] = artifact_service.infer_content_type(
            artifact.get("name"), _safe_content_type(file.content_type)
        )
        db.set(artifact_service.ARTIFACTS, artifact["id"], artifact)
    return _to_response(artifact)


@router.get("/{artifact_id}/download")
async def download_artifact_bytes(
    artifact_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    db: AnyDB = Depends(get_db),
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
        media_type=_safe_content_type(artifact_service.infer_content_type(artifact.get("name"), artifact.get("content_type"))),
        headers={
            "Content-Disposition": (
                f'attachment; filename="{_safe_filename(artifact.get("name"))}"'
            ),
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.patch("/{artifact_id}", response_model=ArtifactResponse)
async def update_artifact(
    artifact_id: UUID,
    artifact_in: ArtifactUpdate,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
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
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: AnyDB = Depends(get_db),
):
    """Soft-delete an artifact."""
    artifact = await artifact_service.get_artifact_by_id(db, artifact_id)
    if artifact is None or artifact.workspace_id != workspace.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Artifact not found")
    await artifact_service.delete_artifact(db, artifact)
    return None
