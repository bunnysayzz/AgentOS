"""Connector queries: catalog, connection status, approval polling.

Strict membership (no guest demo read): connection status and
approval params are workspace-private even though credentials are
never in the payload. API key read scope is enforced by
require_workspace exactly as on REST.
"""

from graphql import GraphQLError
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.types.connector import Connector, ConnectorApproval
from app.services import connector_approval_service, connector_service


async def resolve_connectors(
    info: Info[GraphQLContext, None], workspace_id: str
) -> list[Connector]:
    """Connector catalog with this workspace's connections.

    REST twin: GET /workspaces/{id}/connectors. No credential
    material exists in the catalog payload.
    """
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    catalog = connector_service.catalog(ctx.db, str(workspace["id"]))
    return [Connector.from_row(row) for row in catalog.get("connectors") or []]


async def resolve_connector_approval(
    info: Info[GraphQLContext, None], workspace_id: str, approval_id: str
) -> ConnectorApproval:
    """Poll one connector write approval. Cross-workspace ids 404."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    row = connector_approval_service.get_approval(
        ctx.db, str(workspace["id"]), str(approval_id)
    )
    if row is None:
        raise GraphQLError(
            "Approval not found", extensions={"code": "NOT_FOUND"}
        )
    return ConnectorApproval.from_row(row)
