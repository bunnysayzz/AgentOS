"""Governance GraphQL fields (#409 to #414).

External surface: A2A card/delegate/poll and OTel ingest run here
with an API key, same budget and approval gate as UI runs. The rest
mirror the internal REST governance routes. Payloads are JSON
scalars because these are operator records, not a typed domain yet;
the shapes are the service dicts, documented in docs/GOVERNANCE.md.
"""

import strawberry
from strawberry.types import Info

from app.core.collections import AGENTS, CUSTOM_MCP_SERVERS, RUNS
from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.mutations.common import (
    _bad_input,
    _not_found,
    map_service_error,
    require_signed_in,
)
from app.services import governance_service as gov


def _user_id(ctx) -> str:
    return str(ctx.user.get("id") or "")


async def _agent(ctx, workspace_id: str, agent_id: str) -> dict:
    agent = ctx.db.get(AGENTS, str(agent_id))
    if agent is None or str(agent.get("workspace_id")) != str(workspace_id):
        raise _not_found("Agent not found")
    return agent


# ─── Queries ─────────────────────────────────────────────────────────

async def resolve_governance(info: Info[GraphQLContext, None],
                             workspace_id: str) -> strawberry.scalars.JSON:
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    return gov.governance_overview(ctx.db, str(workspace["id"]))


async def resolve_agent_card(info: Info[GraphQLContext, None],
                             workspace_id: str,
                             agent_id: str) -> strawberry.scalars.JSON:
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "read")
    agent = await _agent(ctx, str(workspace["id"]), agent_id)
    return gov.agent_card(agent, str(workspace["id"]))


async def resolve_a2a_task(info: Info[GraphQLContext, None],
                           workspace_id: str,
                           task_id: str) -> strawberry.scalars.JSON:
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "read")
    run = ctx.db.get(RUNS, str(task_id))
    if run is None or str(run.get("workspace_id")) != str(workspace["id"]):
        raise _not_found("Task not found")
    return gov.a2a_task_view(run)


async def resolve_agent_identity(info: Info[GraphQLContext, None],
                                 workspace_id: str,
                                 agent_id: str) -> strawberry.scalars.JSON:
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    return gov.agent_identity_status(ctx.db, str(workspace["id"]), str(agent_id))


# ─── Mutations ───────────────────────────────────────────────────────

async def resolve_simulate_policy(info, workspace_id, candidate,
                                  agent_id=None, limit=50):
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    return gov.simulate_policy(ctx.db, str(workspace["id"]), candidate or {},
                               agent_id=agent_id, limit=limit)


async def resolve_promote_policy(info, workspace_id, policy,
                                 agent_id=None, note=None):
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    return gov.promote_policy(ctx.db, str(workspace["id"]), policy or {},
                              agent_id, note, _user_id(ctx))


async def resolve_rollback_policy(info, workspace_id):
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    try:
        return gov.rollback_policy(ctx.db, str(workspace["id"]), _user_id(ctx))
    except gov.GovernanceError as exc:
        raise map_service_error(exc)


async def resolve_kill_target(info, workspace_id, kind, target_id,
                              target_name=None, reason=None):
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    try:
        return gov.kill_target(ctx.db, str(workspace["id"]), kind, target_id,
                               target_name, reason, _user_id(ctx))
    except gov.GovernanceError as exc:
        raise map_service_error(exc)


async def resolve_restore_target(info, workspace_id, quarantine_id):
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    try:
        return gov.restore_target(ctx.db, str(workspace["id"]),
                                  quarantine_id, _user_id(ctx))
    except gov.GovernanceError as exc:
        raise map_service_error(exc)


async def resolve_evidence_pack(info, workspace_id,
                                date_from=None, date_to=None):
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    return gov.evidence_pack(ctx.db, str(workspace["id"]),
                             date_from=date_from, date_to=date_to,
                             actor_id=_user_id(ctx))


async def resolve_reconcile_costs(info, workspace_id, provider,
                                  provider_total_usd=None, date=None,
                                  model=None, threshold_pct=5.0):
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    return gov.reconcile_costs(
        ctx.db, str(workspace["id"]), provider=provider,
        provider_total_usd=provider_total_usd, date=date, model=model,
        threshold_pct=threshold_pct, actor_id=_user_id(ctx))


async def resolve_delegate_a2a_task(info, workspace_id, agent_id, message):
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    agent = await _agent(ctx, str(workspace["id"]), agent_id)
    if not str(message or "").strip():
        raise _bad_input("message is required")
    try:
        return await gov.delegate_a2a_task(
            ctx.db, str(workspace["id"]), agent, str(message), _user_id(ctx))
    except gov.GovernanceError as exc:
        raise map_service_error(exc)


async def resolve_ingest_external_trace(info, workspace_id, payload):
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    try:
        return gov.ingest_otel_trace(ctx.db, str(workspace["id"]),
                                     payload or {}, _user_id(ctx))
    except gov.GovernanceError as exc:
        raise map_service_error(exc)


async def resolve_revoke_agent_identity(info, workspace_id, agent_id):
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    return gov.revoke_agent_identity(ctx.db, str(workspace["id"]),
                                     str(agent_id), _user_id(ctx))


async def resolve_restore_agent_identity(info, workspace_id, agent_id):
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    return gov.restore_agent_identity(ctx.db, str(workspace["id"]),
                                      str(agent_id), _user_id(ctx))


async def resolve_reapprove_mcp_tool(info, workspace_id, server_id, tool_name):
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    server = ctx.db.get(CUSTOM_MCP_SERVERS, str(server_id))
    if server is None or str(server.get("workspace_id") or "") != str(workspace["id"]):
        raise _not_found("MCP server not found")
    try:
        return gov.reapprove_mcp_tool(ctx.db, server, tool_name, _user_id(ctx))
    except gov.GovernanceError as exc:
        raise map_service_error(exc)
