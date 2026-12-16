"""Invoke a connector action over GraphQL.

Read actions run immediately through the same connector service
(and SSRF guards inside the handlers) as REST and agent tools.
Write actions do not run: they create a pending approval binding
the exact params, and a workspace member decides it in the UI.
The API key that requested a write can never approve it.

Access is Member+ with the write API-key scope, same as the REST
action route. A read-only key and a Viewer both get FORBIDDEN.
"""

import strawberry
from graphql import GraphQLError
from strawberry.scalars import JSON
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.types.connector import ConnectorActionResult
from app.services import connector_approval_service, connector_service
from app.services.connectors.sdk import ConnectorError


async def resolve_invoke_connector_action(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    connection_id: str,
    action_name: str,
    params: JSON | None = None,
) -> ConnectorActionResult:
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    ws_id = str(workspace["id"])
    clean_params = params if isinstance(params, dict) else {}
    if params is not None and not isinstance(params, dict):
        raise GraphQLError(
            "params must be a JSON object",
            extensions={"code": "BAD_USER_INPUT"},
        )
    try:
        is_write = connector_service.action_is_write(
            ctx.db, ws_id, str(connection_id), str(action_name)
        )
        if is_write:
            approval = connector_approval_service.request_write(
                ctx.db,
                ws_id,
                str(connection_id),
                str(action_name),
                clean_params,
                user_id=str(ctx.user.get("id") or ""),
            )
            return ConnectorActionResult(
                ok=False,
                status="approval_required",
                result=None,
                approval_id=strawberry.ID(str(approval["id"])),
                detail=(
                    "This action writes outside AgentOS, so it is "
                    "parked for approval. A workspace member approves "
                    "it on the Connectors page; poll connectorApproval "
                    "for the outcome."
                ),
            )
        outcome = await connector_service.run_action(
            ctx.db, ws_id, str(connection_id), str(action_name), clean_params
        )
    except ConnectorError as exc:
        code = "NOT_FOUND" if exc.status_code == 404 else "BAD_USER_INPUT"
        raise GraphQLError(exc.message, extensions={"code": code}) from None
    return ConnectorActionResult(
        ok=bool(outcome.get("ok")),
        status="completed" if outcome.get("ok") else "failed",
        result=outcome.get("result"),
        approval_id=None,
        detail=outcome.get("detail"),
    )
