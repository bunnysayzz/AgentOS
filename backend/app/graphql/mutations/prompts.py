"""Prompt mutations (PR 7).

Same service functions, same workspace checks, same roles as the
REST twins: admin or above for create, update, delete, new
version and rollback. A plain member could edit a prompt here
while REST needed admin, so the gate is admin now, matching
``require_prompt_edit_permission`` from PR #219. Delete returns
a payload with the prompt plus a success flag, because REST
answers 204 there. A prompt that lives in another workspace
404s here; a global prompt with no workspace is editable by a
superuser only, again matching REST. These mutations are
workspace-scoped.
"""

import strawberry
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.mutations.common import (
    _forbidden,
    _not_found,
    build_input,
    map_service_error,
    require_signed_in,
    set_fields,
)
from app.graphql.mutations.inputs import (
    PromptCreateInput,
    PromptUpdateInput,
    PromptVersionCreateInput,
)
from app.graphql.types.prompt import Prompt, PromptVersion
from app.schemas.prompt import (
    PromptCreate,
    PromptUpdate,
    PromptVersionCreate,
)
from app.services import prompt_service


@strawberry.type
class DeletePromptPayload:
    """Delete result: the prompt as it was, plus a success flag."""

    success: bool
    prompt: Prompt


async def _prompt_in_workspace(
    ctx: GraphQLContext, workspace: dict, prompt_id: str
) -> dict:
    """Load a prompt that belongs to this workspace, or 404.

    A global prompt (no workspace) is reachable here, the same
    as on the read path, but only a superuser may touch it:
    that is the REST edit gate, and a member or admin of any
    workspace gets FORBIDDEN on it instead.
    """
    row = await prompt_service.get_prompt_by_id(ctx.db, str(prompt_id))
    if row is None:
        raise _not_found("Prompt not found")
    if row.get("workspace_id") is None:
        if not ctx.user.get("is_superuser"):
            raise _forbidden("Superuser role required to modify global prompts")
        return row
    if str(row.get("workspace_id") or "") != str(workspace["id"]):
        raise _not_found("Prompt not found")
    return row


async def resolve_create_prompt(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    input: PromptCreateInput,
) -> Prompt:
    """Create a prompt. REST twin: POST /workspaces/{id}/prompts."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    prompt_in = build_input(PromptCreate, set_fields(input))
    try:
        row = await prompt_service.create_prompt(
            ctx.db, prompt_in, workspace_id=str(workspace["id"])
        )
    except prompt_service.PromptError as exc:
        raise map_service_error(exc)
    return Prompt.from_row(row)


async def resolve_update_prompt(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    prompt_id: str,
    input: PromptUpdateInput,
) -> Prompt:
    """Update a prompt. REST twin: PATCH /prompts/{id}."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    row = await _prompt_in_workspace(ctx, workspace, prompt_id)
    prompt_in = build_input(PromptUpdate, set_fields(input))
    row = await prompt_service.update_prompt(ctx.db, row, prompt_in)
    return Prompt.from_row(row)


async def resolve_delete_prompt(
    info: Info[GraphQLContext, None], workspace_id: str, prompt_id: str
) -> DeletePromptPayload:
    """Delete a prompt. REST twin: DELETE /prompts/{id}."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    row = await _prompt_in_workspace(ctx, workspace, prompt_id)
    await prompt_service.delete_prompt(ctx.db, row)
    return DeletePromptPayload(success=True, prompt=Prompt.from_row(row))


async def resolve_create_prompt_version(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    prompt_id: str,
    input: PromptVersionCreateInput,
) -> PromptVersion:
    """Add a version to a prompt. REST twin: POST /prompts/{id}/versions."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    row = await _prompt_in_workspace(ctx, workspace, prompt_id)
    version_in = build_input(PromptVersionCreate, set_fields(input))
    version = await prompt_service.create_version(ctx.db, row, version_in)
    return PromptVersion.from_row(version)


async def resolve_rollback_prompt_version(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    prompt_id: str,
    version: int,
) -> PromptVersion:
    """Roll back to an older version. REST twin: POST /prompts/{id}/rollback/{v}."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    row = await _prompt_in_workspace(ctx, workspace, prompt_id)
    try:
        version_row = await prompt_service.rollback_to_version(
            ctx.db, row, version
        )
    except prompt_service.VersionNotFoundError as exc:
        raise map_service_error(exc)
    return PromptVersion.from_row(version_row)
