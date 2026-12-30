"""Prompt Registry API routes."""

import logging
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field, ValidationError

from app.api.deps import check_api_key_scope, get_current_active_user, get_current_user_or_guest
from app.api.workspaces import require_workspace_access, workspace_access
from app.core.database import get_db
from app.core.db import AnyDB
from app.core.enums import MembershipRole
from app.core.rows import UserRow, WorkspaceRow
from app.schemas.prompt import (
    PromptCreate,
    PromptResponse,
    PromptUpdate,
    PromptVersionCreate,
    PromptVersionResponse,
)
from app.services import draft_service, prompt_service

router = APIRouter(tags=["Prompts"], redirect_slashes=False)

logger = logging.getLogger(__name__)


def _safe_prompt_responses(prompts: list[dict]) -> list[PromptResponse]:
    """Validate prompt rows one by one, skipping legacy rows that fail.

    Same failure mode as the tools list: one bad stored doc must not 500
    the whole public list. Skip the bad row and log it.
    """
    out: list[PromptResponse] = []
    for prompt in prompts:
        try:
            out.append(PromptResponse.model_validate(prompt))
        except ValidationError as exc:
            logger.warning(
                "Skipping prompt row that fails validation: id=%s slug=%s errors=%s",
                prompt.get("id"),
                prompt.get("slug"),
                exc.errors(),
            )
    return out


# ─── Dependency ─────────────────────────────────────


async def get_prompt_or_404(
    prompt_id: UUID,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_user_or_guest),
) -> dict:
    """Get a prompt and verify access.

    Guests can read public prompts and prompts in the demo workspace;
    anything else needs a workspace membership, as before.
    """
    from app.api.deps import is_guest_user
    from app.services import demo_service

    prompt = await prompt_service.get_prompt_by_id(db, prompt_id)
    if prompt is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Prompt not found")

    # Public prompts (no workspace) are readable by everyone, guests included.
    if not prompt.workspace_id:
        return prompt

    if is_guest_user(current_user):
        demo = await demo_service.get_demo_workspace(db)
        if demo is not None and str(prompt.workspace_id) == str(demo["id"]):
            return prompt
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")

    # A signed-in caller never reads the demo workspace: it does not
    # exist for them, on any path, so a demo prompt 404s here rather
    # than 403ing as a non-member read.
    demo = await demo_service.get_demo_workspace(db)
    if demo is not None and str(prompt.workspace_id) == str(demo["id"]):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Prompt not found")

    # Check access for workspace-scoped prompts
    return await _check_prompt_access(db, prompt, current_user)


async def get_prompt_for_read(
    prompt_id: UUID,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_user_or_guest),
) -> dict:
    """Get a prompt for a read-only endpoint.

    Same as :func:`get_prompt_or_404`, except the read path used to let
    the public demo workspace be read by everyone, signed-in or not.
    The demo is guest-only now: guests read it, a signed-in caller
    gets 404, as if the prompt did not exist. Mutations use
    :func:`require_prompt_edit_permission` instead, which needs an
    admin role on workspace prompts and a superuser on global ones.
    """
    from app.api.deps import is_guest_user
    from app.services import demo_service

    prompt = await prompt_service.get_prompt_by_id(db, prompt_id)
    if prompt is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Prompt not found")

    if not prompt.workspace_id:
        return prompt

    demo = await demo_service.get_demo_workspace(db)
    if demo is not None and str(prompt.workspace_id) == str(demo["id"]):
        if is_guest_user(current_user):
            return prompt
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Prompt not found")

    return await _check_prompt_access(db, prompt, current_user)


async def _check_prompt_access(db, prompt, current_user) -> dict:
    """Membership check shared by the read and mutation dependencies."""
    from app.api.deps import is_guest_user

    if is_guest_user(current_user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")

    if not current_user.get("is_superuser"):
        from app.services import workspace_service
        membership = await workspace_service.get_workspace_membership(
            db, current_user["id"], prompt.workspace_id
        )
        if membership is None:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")

    return prompt


async def require_prompt_edit_permission(
    current_user: UserRow = Depends(get_current_active_user),
    prompt: dict = Depends(get_prompt_or_404),
    db: AnyDB = Depends(get_db),
) -> dict:
    """Require member role for workspace prompts, superuser for global.

    Members create and edit prompts (the UI shows them the buttons);
    viewers and guests cannot. Delete stays admin-only through
    require_prompt_delete_permission. Only a superuser can touch a
    global (workspace-less) prompt.
    """
    if prompt.workspace_id:
        from app.services import workspace_service
        membership = await workspace_service.get_workspace_membership(
            db, current_user["id"], prompt.workspace_id
        )
        if not (membership and membership.get("role") in (MembershipRole.MEMBER, MembershipRole.ADMIN, MembershipRole.OWNER)):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Member role required to modify this prompt",
            )
    elif not current_user.get("is_superuser"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Superuser role required to modify global prompts",
        )
    return prompt


async def require_prompt_delete_permission(
    current_user: UserRow = Depends(get_current_active_user),
    prompt: dict = Depends(get_prompt_or_404),
    db: AnyDB = Depends(get_db),
) -> dict:
    """Delete is admin-only; create/edit/version are member-level."""
    if prompt.workspace_id:
        from app.services import workspace_service
        membership = await workspace_service.get_workspace_membership(
            db, current_user["id"], prompt.workspace_id
        )
        if not (membership and membership.get("role") in (MembershipRole.ADMIN, MembershipRole.OWNER)):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Admin role required to delete this prompt",
            )
    elif not current_user.get("is_superuser"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Superuser role required to modify global prompts",
        )
    return prompt


# ─── Workspace-scoped Prompts ───────────────────────


@router.get(
    "/workspaces/{workspace_id}/prompts",
    response_model=list[PromptResponse],
)
@router.get(
    "/workspaces/{workspace_id}/prompts/",
    response_model=list[PromptResponse],
)
async def list_prompts(
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=100),
    db: AnyDB = Depends(get_db),
):
    """List prompts in a workspace."""
    prompts, total = await prompt_service.list_workspace_prompts(
        db, workspace.id, page=page, page_size=page_size
    )
    return [PromptResponse.model_validate(p) for p in prompts]


@router.post(
    "/workspaces/{workspace_id}/prompts",
    response_model=PromptResponse,
    status_code=status.HTTP_201_CREATED,
)
@router.post(
    "/workspaces/{workspace_id}/prompts/",
    response_model=PromptResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_prompt(
    prompt_in: PromptCreate,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    """Create a prompt in a workspace (Member+)."""
    try:
        prompt = await prompt_service.create_prompt(db, prompt_in, workspace_id=workspace.id)
        return PromptResponse.model_validate(prompt)
    except prompt_service.PromptSlugTakenError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=e.message)


# ─── Public Prompts ─────────────────────────────────


@router.post("/prompts", response_model=PromptResponse, status_code=status.HTTP_201_CREATED)
async def create_global_prompt(
    prompt_in: PromptCreate,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Create a global prompt (no workspace context)."""
    try:
        prompt = await prompt_service.create_prompt(db, prompt_in, workspace_id=None)
        return PromptResponse.model_validate(prompt)
    except prompt_service.PromptSlugTakenError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=e.message)


@router.get("/prompts/public", response_model=list[PromptResponse])
async def list_public_prompts(
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=100),
    db: AnyDB = Depends(get_db),
):
    """List all public prompts."""
    prompts, total = await prompt_service.list_workspace_prompts(
        db, None, page=page, page_size=page_size
    )
    return _safe_prompt_responses(prompts)


# ─── Single Prompt Operations ───────────────────────


@router.get("/prompts/{prompt_id}", response_model=PromptResponse)
async def get_prompt(prompt: dict = Depends(get_prompt_for_read)):
    """Get a prompt by ID."""
    return PromptResponse.model_validate(prompt)


@router.patch("/prompts/{prompt_id}", response_model=PromptResponse)
async def update_prompt(
    prompt_in: PromptUpdate,
    prompt: dict = Depends(require_prompt_edit_permission),
    db: AnyDB = Depends(get_db),
):
    """Update prompt metadata."""
    prompt = await prompt_service.update_prompt(db, prompt, prompt_in)
    return PromptResponse.model_validate(prompt)


@router.delete("/prompts/{prompt_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_prompt(
    prompt: dict = Depends(require_prompt_delete_permission),
    db: AnyDB = Depends(get_db),
):
    """Delete a prompt (soft-delete)."""
    await prompt_service.delete_prompt(db, prompt)
    return None


# ─── Version Management ─────────────────────────────


@router.get(
    "/prompts/{prompt_id}/versions",
    response_model=list[PromptVersionResponse],
)
async def list_versions(
    prompt: dict = Depends(get_prompt_for_read),
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=100),
    db: AnyDB = Depends(get_db),
):
    """List all versions of a prompt."""
    versions, total = await prompt_service.list_versions(
        db, prompt.id, page=page, page_size=page_size
    )
    return [PromptVersionResponse.model_validate(v) for v in versions]


@router.post(
    "/prompts/{prompt_id}/versions",
    response_model=PromptVersionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_version(
    version_in: PromptVersionCreate,
    prompt: dict = Depends(require_prompt_edit_permission),
    db: AnyDB = Depends(get_db),
):
    """Create a new version of a prompt."""
    version = await prompt_service.create_version(db, prompt, version_in)
    return PromptVersionResponse.model_validate(version)


@router.get(
    "/prompts/{prompt_id}/versions/{version}",
    response_model=PromptVersionResponse,
)
async def get_version(
    version: int,
    prompt: dict = Depends(get_prompt_for_read),
    db: AnyDB = Depends(get_db),
):
    """Get a specific version of a prompt."""
    ver = await prompt_service.get_version(db, prompt.id, version)
    if ver is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Version not found")
    return PromptVersionResponse.model_validate(ver)


@router.post(
    "/prompts/{prompt_id}/rollback/{version}",
    response_model=PromptVersionResponse,
)
async def rollback_version(
    version: int,
    prompt: dict = Depends(require_prompt_edit_permission),
    db: AnyDB = Depends(get_db),
):
    """Rollback to a previous version (creates a new version with old content)."""
    try:
        ver = await prompt_service.rollback_to_version(db, prompt, version)
        return PromptVersionResponse.model_validate(ver)
    except prompt_service.VersionNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Version not found")



# ─── Promotion labels (#502) ────────────────────────
# staging / production pointers on versions. Promote and rollback
# are one click each and never create a version; agents bound to a
# label serve the pointed-at version.

class PromptLabelPromote(BaseModel):
    label: str = Field(..., pattern="^(staging|production)$")
    version: int = Field(..., ge=1)


@router.post("/prompts/{prompt_id}/labels", response_model=PromptResponse)
async def promote_prompt_label(
    body: PromptLabelPromote,
    prompt: dict = Depends(require_prompt_edit_permission),
    current_user: UserRow = Depends(get_current_active_user),
    db: AnyDB = Depends(get_db),
):
    """Promote a version to staging or production (Member+)."""
    check_api_key_scope("write")
    try:
        updated = await prompt_service.set_prompt_label(
            db, prompt, body.label, body.version,
            by=str(current_user.get("id") or ""),
        )
    except prompt_service.VersionNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Version not found")
    except prompt_service.PromptError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)
    return PromptResponse.model_validate(updated)


@router.post("/prompts/{prompt_id}/labels/{label}/rollback", response_model=PromptResponse)
async def rollback_prompt_label(
    label: str,
    prompt: dict = Depends(require_prompt_edit_permission),
    current_user: UserRow = Depends(get_current_active_user),
    db: AnyDB = Depends(get_db),
):
    """Roll a label back to its previous version (Member+)."""
    check_api_key_scope("write")
    try:
        updated = await prompt_service.rollback_prompt_label(
            db, prompt, label, by=str(current_user.get("id") or ""),
        )
    except prompt_service.PromptError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)
    return PromptResponse.model_validate(updated)


# ─── Draft / publish review ─────────────────────────
# A prompt draft holds new content aside; agents keep running the
# current version until the draft is published as the next version.

@router.get("/prompts/{prompt_id}/draft")
async def get_prompt_draft(
    prompt: dict = Depends(require_prompt_edit_permission),
    db: AnyDB = Depends(get_db),
):
    """Draft + diff against the current prompt version (Member+)."""
    return await draft_service.review(db, "prompt", prompt)


@router.put("/prompts/{prompt_id}/draft")
async def save_prompt_draft(
    body: dict = Body(...),
    prompt: dict = Depends(require_prompt_edit_permission),
    current_user: UserRow = Depends(get_current_active_user),
    db: AnyDB = Depends(get_db),
):
    """Save draft content without creating a version (Member+)."""
    check_api_key_scope("write")
    try:
        draft_service.save_draft(
            db, "prompt", prompt, body.get("fields") or {},
            user_id=str(current_user.id),
        )
    except draft_service.DraftError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    return await draft_service.review(db, "prompt", prompt)


@router.post("/prompts/{prompt_id}/draft/publish")
async def publish_prompt_draft(
    prompt: dict = Depends(require_prompt_edit_permission),
    current_user: UserRow = Depends(get_current_active_user),
    db: AnyDB = Depends(get_db),
):
    """Publish the draft as the next prompt version (Member+)."""
    check_api_key_scope("write")
    try:
        updated = await draft_service.publish(
            db, "prompt", prompt, user_id=str(current_user.id)
        )
    except draft_service.DraftError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    return PromptResponse.model_validate(updated)


@router.delete("/prompts/{prompt_id}/draft")
async def discard_prompt_draft(
    prompt: dict = Depends(require_prompt_edit_permission),
    db: AnyDB = Depends(get_db),
):
    """Discard the draft; the current version is untouched (Member+)."""
    check_api_key_scope("write")
    return {"discarded": draft_service.discard_draft(db, "prompt", prompt)}


# ─── Template Rendering ─────────────────────────────


@router.post(
    "/prompts/{prompt_id}/render",
    response_model=dict,
)
async def render_prompt(
    variables: dict[str, str] | None = None,
    version: int | None = Query(None),
    prompt: dict = Depends(get_prompt_for_read),
    db: AnyDB = Depends(get_db),
):
    """Render a prompt template with variable substitution."""
    try:
        content = await prompt_service.render_prompt(db, prompt, variables, version=version)
        return {"content": content, "prompt_id": str(prompt.id), "version": version or prompt.current_version}
    except prompt_service.VersionNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Version not found")
