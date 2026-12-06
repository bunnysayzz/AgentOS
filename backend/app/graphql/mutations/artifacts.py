"""Artifact metadata mutations (PR 8).

Same service functions, same checks, same roles as the REST
twins: create and update are member or above, delete is admin.
Upload and download stay REST, because a file body is not a
GraphQL value.
"""

import strawberry
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.mutations.common import (
    _bad_input,
    _not_found,
    build_input,
    require_signed_in,
    set_fields,
)
from app.graphql.mutations.inputs import (
    ArtifactCreateInput,
    ArtifactUpdateInput,
)
from app.graphql.types.artifact import Artifact
from app.schemas.artifact import ArtifactCreate, ArtifactUpdate
from app.services import artifact_service, object_storage
from app.services.artifact_service import ArtifactError


@strawberry.type
class DeleteArtifactPayload:
    """Delete result: the artifact as it was, plus a success flag."""

    success: bool
    artifact: Artifact


async def _artifact_in_workspace(
    ctx: GraphQLContext, workspace: dict, artifact_id: str
) -> dict:
    """Load an artifact that belongs to this workspace, or 404."""
    row = await artifact_service.get_artifact_by_id(ctx.db, str(artifact_id))
    if row is None or str(row.get("workspace_id") or "") != str(workspace["id"]):
        raise _not_found("Artifact not found")
    return row


async def resolve_create_artifact(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    input: ArtifactCreateInput,
) -> Artifact:
    """Create artifact metadata. REST twin: POST .../artifacts."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    body = build_input(ArtifactCreate, set_fields(input))
    try:
        row = await artifact_service.create_artifact(
            ctx.db, str(workspace["id"]), body, data=None
        )
    except (ArtifactError, object_storage.StorageConfigError) as exc:
        raise _bad_input(str(exc))
    return Artifact.from_row(row)


async def resolve_update_artifact(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    id: str,
    input: ArtifactUpdateInput,
) -> Artifact:
    """Update artifact metadata. REST twin: PUT .../artifacts/{id}."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    row = await _artifact_in_workspace(ctx, workspace, id)
    body = build_input(ArtifactUpdate, set_fields(input))
    try:
        row = await artifact_service.update_artifact(
            ctx.db, row, body, data=None
        )
    except (ArtifactError, object_storage.StorageConfigError) as exc:
        raise _bad_input(str(exc))
    return Artifact.from_row(row)


async def resolve_delete_artifact(
    info: Info[GraphQLContext, None], workspace_id: str, id: str
) -> DeleteArtifactPayload:
    """Delete an artifact. REST twin: DELETE .../artifacts/{id} (Admin+)."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    row = await _artifact_in_workspace(ctx, workspace, id)
    try:
        await artifact_service.delete_artifact(ctx.db, row)
    except (ArtifactError, object_storage.StorageConfigError) as exc:
        raise _bad_input(str(exc))
    return DeleteArtifactPayload(success=True, artifact=Artifact.from_row(row))
