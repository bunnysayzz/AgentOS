"""Orchestrator mutations (PR 8).

Same service functions, same workspace checks, same roles as the
REST twins: member or above for create, update and delete. The
service raises ``OrchestratorValidationError`` (a plain
``ValueError``) for a bad strategy, supervisor or member list, and
REST maps that to 400, so the resolvers do the same. Delete
returns a payload with the orchestrator plus a success flag,
because REST answers 204 there.
"""

import dataclasses

import strawberry
from strawberry import UNSET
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
    OrchestratorCreateInput,
    OrchestratorUpdateInput,
)
from app.graphql.types.orchestrator import Orchestrator
from app.api.orchestrators import OrchestratorCreate, OrchestratorUpdate
from app.services import orchestrator_service


@strawberry.type
class DeleteOrchestratorPayload:
    """Delete result: the orchestrator as it was, plus a success flag."""

    success: bool
    orchestrator: Orchestrator


async def _orchestrator_in_workspace(
    ctx: GraphQLContext, workspace: dict, orchestrator_id: str
) -> dict:
    """Load an orchestrator that belongs to this workspace, or 404."""
    row = await orchestrator_service.get_orchestrator_by_id(
        ctx.db, str(orchestrator_id)
    )
    if row is None or str(row.get("workspace_id") or "") != str(workspace["id"]):
        raise _not_found("Orchestrator not found")
    return row


def _members_as_dicts(data: dict) -> dict:
    """Strawberry member inputs are dataclasses; the Pydantic body
    wants plain dicts. A field the client left out stays UNSET on
    the dataclass, so drop those keys instead of handing Pydantic
    a sentinel it cannot read as a string.
    """
    members = data.get("members")
    if members is not None:
        data["members"] = [
            {
                key: value
                for key, value in dataclasses.asdict(m).items()
                if value is not UNSET
            }
            for m in members
        ]
    return data


async def resolve_create_orchestrator(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    input: OrchestratorCreateInput,
) -> Orchestrator:
    """Create an orchestrator. REST twin: POST /workspaces/{id}/orchestrators."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    data = _members_as_dicts(set_fields(input))
    body = build_input(OrchestratorCreate, data)
    try:
        row = await orchestrator_service.create_orchestrator(
            ctx.db,
            str(workspace["id"]),
            body.name,
            [m.model_dump() for m in body.members],
            supervisor_agent_id=body.supervisor_agent_id,
            description=body.description,
            strategy=body.strategy,
            max_handoffs=body.max_handoffs,
            max_retries_per_member=body.max_retries_per_member,
            created_by=str(ctx.user.get("id") or ""),
        )
    except orchestrator_service.OrchestratorValidationError as exc:
        raise _bad_input(str(exc))
    return Orchestrator.from_row(row)


async def resolve_update_orchestrator(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    id: str,
    input: OrchestratorUpdateInput,
) -> Orchestrator:
    """Update an orchestrator. REST twin: PATCH .../orchestrators/{oid}."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    row = await _orchestrator_in_workspace(ctx, workspace, id)
    data = _members_as_dicts(set_fields(input))
    body = build_input(OrchestratorUpdate, data)
    try:
        row = await orchestrator_service.update_orchestrator(
            ctx.db, row, body.model_dump(exclude_unset=True)
        )
    except orchestrator_service.OrchestratorValidationError as exc:
        raise _bad_input(str(exc))
    return Orchestrator.from_row(row)


async def resolve_delete_orchestrator(
    info: Info[GraphQLContext, None], workspace_id: str, id: str
) -> DeleteOrchestratorPayload:
    """Delete an orchestrator. REST twin: DELETE .../orchestrators/{oid}."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    row = await _orchestrator_in_workspace(ctx, workspace, id)
    await orchestrator_service.delete_orchestrator(ctx.db, row)
    return DeleteOrchestratorPayload(
        success=True, orchestrator=Orchestrator.from_row(row)
    )
