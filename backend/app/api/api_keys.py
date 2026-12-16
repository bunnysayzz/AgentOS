"""API Key management API routes."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status

from app.api.deps import get_current_active_user, require_api_key_scope
from app.core.database import get_db
from app.core.db import AnyDB
from app.core.rows import UserRow
from app.schemas.user import ApiKeyCreate, ApiKeyCreatedResponse, ApiKeyResponse
from app.services import api_key_service, audit_service

router = APIRouter(prefix="/api-keys", tags=["API Keys"])


@router.get("", response_model=list[ApiKeyResponse])
@router.get("/", response_model=list[ApiKeyResponse])
async def list_api_keys(
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """List all API keys for the current user."""
    keys = await api_key_service.list_user_api_keys(db, current_user.id)
    return [
        ApiKeyResponse(
            id=k.id,
            name=k.name,
            key_prefix=k.key_prefix,
            is_active=k.is_active,
            scopes=k.scopes,
            last_used_at=k.last_used_at,
            expires_at=k.expires_at,
            created_at=k.created_at,
        )
        for k in keys
    ]


@router.post("", response_model=ApiKeyCreatedResponse, status_code=status.HTTP_201_CREATED)
@router.post("/", response_model=ApiKeyCreatedResponse, status_code=status.HTTP_201_CREATED)
async def create_api_key(
    key_in: ApiKeyCreate,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
    _scope: None = Depends(require_api_key_scope("admin")),
):
    """Create a new API key. The full key is only returned once.

    Creating keys needs the ``admin`` scope when auth came via an API
    key: a read-only key must not be able to mint itself a full key.
    """
    try:
        api_key, full_key = await api_key_service.create_api_key(
            db, current_user.id, key_in
        )
    except api_key_service.ApiKeyError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)
    audit_service.record_security_event(
        db, "api_key.created",
        user_id=str(current_user.id),
        resource_type="api_key", resource_id=str(api_key.id),
        details={
            "name": api_key.name,
            "key_prefix": api_key.key_prefix,
            "scopes": list(api_key.scopes or []),
        },
    )
    return ApiKeyCreatedResponse(
        id=api_key.id,
        name=api_key.name,
        key_prefix=api_key.key_prefix,
        full_key=full_key,
        is_active=api_key.is_active,
        scopes=api_key.scopes,
        last_used_at=api_key.last_used_at,
        expires_at=api_key.expires_at,
        created_at=api_key.created_at,
    )


@router.delete("/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_api_key(
    key_id: UUID,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
    _scope: None = Depends(require_api_key_scope("admin")),
):
    """Revoke an API key.

    Revoking needs the ``admin`` scope for key callers, same as
    creating: a read-only key must not be able to revoke other keys.
    """
    try:
        await api_key_service.revoke_api_key(db, key_id, current_user.id)
        audit_service.record_security_event(
            db, "api_key.revoked",
            user_id=str(current_user.id),
            resource_type="api_key", resource_id=str(key_id),
        )
    except api_key_service.ApiKeyNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="API key not found",
        )
    return None
