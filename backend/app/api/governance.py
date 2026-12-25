"""Governance API (#409 to #414), internal REST twin of the GraphQL
fields. Reads need membership, writes need admin for incident and
identity actions and member for simulation. Guests never pass:
no demo read on any route here.
"""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.api.deps import get_current_active_user
from app.api.workspaces import workspace_access
from app.core.collections import AGENTS, CUSTOM_MCP_SERVERS
from app.core.database import get_db
from app.core.db import AnyDB
from app.core.enums import MembershipRole
from app.core.rows import UserRow, WorkspaceRow
from app.services import governance_service as gov

router = APIRouter(prefix="/workspaces/{workspace_id}/governance",
                   tags=["governance"])


def _raise(exc: gov.GovernanceError):
    raise HTTPException(status_code=exc.status_code, detail=exc.message)


class PolicyIn(BaseModel):
    budget_cap_usd: float | None = Field(None, ge=0)
    approval_mode: str | None = None
    tool_allowlist: list[str] = []
    tool_denylist: list[str] = []


class SimulateIn(BaseModel):
    candidate: PolicyIn
    agent_id: str | None = None
    limit: int = Field(50, ge=1, le=500)


class PromoteIn(BaseModel):
    policy: PolicyIn
    agent_id: str | None = None
    note: str | None = None


class KillIn(BaseModel):
    kind: str
    target_id: str
    target_name: str | None = None
    reason: str | None = None


class ReconcileIn(BaseModel):
    provider: str
    provider_total_usd: float | None = Field(None, ge=0)
    date: str | None = None
    model: str | None = None
    threshold_pct: float = Field(5.0, gt=0, le=100)


class ArgPolicyIn(BaseModel):
    policy: dict = {}


class A2aImportIn(BaseModel):
    url: str


@router.get("")
async def overview(
    workspace: WorkspaceRow = Depends(workspace_access()),
    db: AnyDB = Depends(get_db),
):
    return gov.governance_overview(db, str(workspace.id))


@router.post("/policy/simulate")
async def simulate(
    body: SimulateIn,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    return gov.simulate_policy(
        db, str(workspace.id), body.candidate.model_dump(),
        agent_id=body.agent_id, limit=body.limit)


@router.post("/policy/promote")
async def promote(
    body: PromoteIn,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    return gov.promote_policy(
        db, str(workspace.id), body.policy.model_dump(),
        body.agent_id, body.note, str(current_user.id))


@router.post("/policy/rollback")
async def rollback(
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    try:
        return gov.rollback_policy(db, str(workspace.id), str(current_user.id))
    except gov.GovernanceError as exc:
        _raise(exc)


@router.post("/incident/kill")
async def kill(
    body: KillIn,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    try:
        return gov.kill_target(
            db, str(workspace.id), body.kind, body.target_id,
            body.target_name, body.reason, str(current_user.id))
    except gov.GovernanceError as exc:
        _raise(exc)


@router.post("/incident/restore/{quarantine_id}")
async def restore(
    quarantine_id: str,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    try:
        return gov.restore_target(
            db, str(workspace.id), quarantine_id, str(current_user.id))
    except gov.GovernanceError as exc:
        _raise(exc)


@router.get("/incident/evidence-pack")
async def evidence_pack(
    date_from: str | None = None,
    date_to: str | None = None,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    return gov.evidence_pack(
        db, str(workspace.id), date_from=date_from, date_to=date_to,
        actor_id=str(current_user.id))


@router.post("/cost/reconcile")
async def reconcile(
    body: ReconcileIn,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    return gov.reconcile_costs(
        db, str(workspace.id), provider=body.provider,
        provider_total_usd=body.provider_total_usd, date=body.date,
        model=body.model, threshold_pct=body.threshold_pct,
        actor_id=str(current_user.id))


@router.get("/agents/{agent_id}/identity")
async def identity_status(
    agent_id: str,
    workspace: WorkspaceRow = Depends(workspace_access()),
    db: AnyDB = Depends(get_db),
):
    return gov.agent_identity_status(db, str(workspace.id), agent_id)


@router.post("/agents/{agent_id}/identity/revoke")
async def identity_revoke(
    agent_id: str,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    return gov.revoke_agent_identity(
        db, str(workspace.id), agent_id, str(current_user.id))


@router.post("/agents/{agent_id}/identity/restore")
async def identity_restore(
    agent_id: str,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    return gov.restore_agent_identity(
        db, str(workspace.id), agent_id, str(current_user.id))


@router.get("/agents/{agent_id}/card")
async def agent_card(
    agent_id: str,
    workspace: WorkspaceRow = Depends(workspace_access()),
    db: AnyDB = Depends(get_db),
):
    agent = db.get(AGENTS, agent_id)
    if agent is None or str(agent.get("workspace_id")) != str(workspace.id):
        raise HTTPException(status_code=404, detail="Agent not found")
    return gov.agent_card(agent, str(workspace.id))


@router.post("/a2a/import")
async def import_a2a_card(
    body: A2aImportIn,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Import an agent by A2A card URL as a draft (Member+).

    A bare origin gets /.well-known/agent-card.json appended. The
    fetch runs through the SSRF guard. A card already imported into
    this workspace returns the existing agent with duplicate=true
    and creates nothing. The draft cannot run until a person
    reviews and activates it.
    """
    import asyncio

    try:
        return await asyncio.to_thread(
            gov.import_agent_card, db, str(workspace.id), body.url,
            str(current_user.id),
        )
    except gov.GovernanceError as exc:
        _raise(exc)


@router.post("/mcp-servers/{server_id}/tools/{tool_name}/reapprove")
async def reapprove_tool(
    server_id: str,
    tool_name: str,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    server = db.get(CUSTOM_MCP_SERVERS, server_id)
    if server is None or str(server.get("workspace_id") or "") != str(workspace.id):
        raise HTTPException(status_code=404, detail="MCP server not found")
    try:
        return gov.reapprove_mcp_tool(db, server, tool_name, str(current_user.id))
    except gov.GovernanceError as exc:
        _raise(exc)


@router.put("/mcp-servers/{server_id}/tools/{tool_name}/arg-policy")
async def arg_policy(
    server_id: str,
    tool_name: str,
    body: ArgPolicyIn,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    server = db.get(CUSTOM_MCP_SERVERS, server_id)
    if server is None or str(server.get("workspace_id") or "") != str(workspace.id):
        raise HTTPException(status_code=404, detail="MCP server not found")
    try:
        return gov.set_mcp_arg_policy(
            db, server, tool_name, body.policy, str(current_user.id))
    except gov.GovernanceError as exc:
        _raise(exc)
