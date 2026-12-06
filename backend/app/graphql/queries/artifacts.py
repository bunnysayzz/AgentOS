"""Artifact queries (PR 6).

Metadata only: content download stays on REST. Each resolver calls
the same service function its REST twin calls, with the same
workspace check through ``require_workspace`` from ``context.py``.
No business logic lives in resolvers.
"""

from graphql import GraphQLError
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.pagination import build_connection, fetch_all
from app.graphql.types.artifact import Artifact, ArtifactConnection
from app.services import artifact_service


def _not_found(detail: str = "Artifact not found") -> GraphQLError:
    return GraphQLError(detail, extensions={"code": "NOT_FOUND"})


async def resolve_artifacts(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    content_type: str | None = None,
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> ArtifactConnection:
    """Artifacts in a workspace, metadata only. REST twin: GET .../artifacts."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "read")
    rows, total = await fetch_all(
        lambda page, page_size: artifact_service.list_workspace_artifacts(
            ctx.db,
            str(workspace["id"]),
            page=page,
            page_size=page_size,
            content_type=content_type,
        )
    )
    return build_connection(
        ArtifactConnection,
        [Artifact.from_row(row) for row in rows],
        total,
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )


async def resolve_artifact(
    info: Info[GraphQLContext, None], workspace_id: str, artifact_id: str
) -> Artifact:
    """One artifact, metadata only. REST twin: GET .../artifacts/{id}."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "read")
    row = await artifact_service.get_artifact_by_id(ctx.db, str(artifact_id))
    if row is None or str(row.get("workspace_id") or "") != str(workspace["id"]):
        raise _not_found()
    return Artifact.from_row(row)
