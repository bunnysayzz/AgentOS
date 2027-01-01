"""Orchestrator CRUD.

An Orchestrator is a strategy plus member agents with roles and an
explicit order. It is NOT a renamed Team: a Team has one routing mode
(supervisor only) and refuses the other two, while an Orchestrator
runs all three for real (supervisor / sequential / parallel). This
file only stores and validates orchestrators; the run loops live in
``orchestrator_runner`` (sequential and parallel) and
``supervisor_service`` (supervisor strategy).

Validation, all fail-fast at create/update time so a run never starts
with a broken orchestrator:

- strategy must be "supervisor", "sequential", or "parallel".
  Anything else (including "swarm") is a 400 with a plain message.
- the supervisor agent is REQUIRED for the supervisor strategy and
  optional for sequential/parallel, where it is used for synthesis.
  When given it must exist in the workspace.
- on update, agents deleted since the last edit are dropped instead
  of refused: a deleted member leaves the member list, a deleted
  supervisor leaves the slot flagged (``supervisor_deleted``) while
  the strategy stays exactly as stored, so an edit flow sending the
  stored list back never fails on a ghost. Create stays fail-fast:
  naming a deleted agent there is still a 400.
- 1 to 10 members, each an agent in the same workspace, each listed
  once, none of them the supervisor (a supervisor cannot delegate to
  itself: that is a one-agent loop, not an orchestrator). An
  orchestrator is never a member either: naming one fails validation
  with a plain message, nesting stays refused by design.
- every member has a non-empty role; member order is list order and
  is stored, because order is the sequential run order.
- each member gets a stable delegate tool name, ``delegate_to_<slug>``,
  derived from its agent name and made unique inside the
  orchestrator (used at run time by the supervisor strategy, stored
  anyway for display parity with teams).
"""

from app.core.collections import ORCHESTRATORS
from app.core.db import AnyDB, now_iso, stamp
from app.services import agent_service
from app.services.agent_team_service import delegate_tool_name

STRATEGIES = ("supervisor", "sequential", "parallel")

MAX_MEMBERS = 10
MIN_HANDOFFS = 1
MAX_HANDOFFS = 25
DEFAULT_MAX_HANDOFFS = 10
DEFAULT_MAX_RETRIES_PER_MEMBER = 1


class OrchestratorValidationError(ValueError):
    """An orchestrator definition is invalid. The API maps this to a 400."""


def public_orchestrator(orchestrator: dict) -> dict:
    """The orchestrator shape the API returns."""
    return {
        "id": str(orchestrator["id"]),
        "workspace_id": str(orchestrator.get("workspace_id") or ""),
        "name": orchestrator.get("name"),
        "description": orchestrator.get("description"),
        "supervisor_agent_id": str(orchestrator.get("supervisor_agent_id") or "") or None,
        "supervisor_agent_name": orchestrator.get("supervisor_agent_name"),
        "supervisor_deleted": bool(orchestrator.get("supervisor_deleted")),
        "members": list(orchestrator.get("members") or []),
        "strategy": orchestrator.get("strategy") or "supervisor",
        "max_handoffs": orchestrator.get("max_handoffs") or DEFAULT_MAX_HANDOFFS,
        "max_retries_per_member": orchestrator.get("max_retries_per_member", DEFAULT_MAX_RETRIES_PER_MEMBER),
        "created_by": orchestrator.get("created_by"),
        "created_at": orchestrator.get("created_at"),
        "updated_at": orchestrator.get("updated_at"),
    }


def _validate_strategy(strategy: str | None) -> str:
    value = (strategy or "supervisor").strip()
    if value not in STRATEGIES:
        raise OrchestratorValidationError(
            f"strategy '{value}' is not supported: pick supervisor, sequential, or parallel"
        )
    return value


def _agent_row(db: AnyDB, agent_id: str) -> dict | None:
    """Load the stored agent row, deleted or not.

    ``agent_service.get_agent_by_id`` hides soft-deleted agents (it
    returns None for them), so it cannot tell a deleted agent from
    one that never existed. Validation needs the distinction: a
    deleted agent is dropped on update and refused on create, while
    a nonexistent one is refused everywhere.
    """
    return db.get(agent_service.AGENTS, str(agent_id))


async def _validate_supervisor(
    db: AnyDB, workspace_id: str, supervisor_agent_id: str | None, strategy: str,
    drop_deleted: bool = False, allow_missing: bool = False,
) -> dict | None:
    """Load the supervisor agent when one is given (or required).

    With ``drop_deleted`` a supervisor whose agent was deleted is
    dropped (``None``) instead of raising: update flows send the
    stored orchestrator back, and a deleted supervisor must not block
    the edit. ``allow_missing`` lets a supervisor-strategy
    orchestrator keep its strategy with no supervisor bound: it stays
    flagged (``supervisor_deleted``) and a run fails clearly instead
    of the update being refused.
    """
    if not supervisor_agent_id:
        if strategy == "supervisor" and not allow_missing:
            raise OrchestratorValidationError(
                "a supervisor-strategy orchestrator needs a supervisor agent"
            )
        return None
    supervisor = _agent_row(db, supervisor_agent_id)
    if supervisor is None or str(supervisor.get("workspace_id") or "") != str(workspace_id):
        raise OrchestratorValidationError("supervisor agent not found in this workspace")
    if supervisor.get("deleted_at"):
        if drop_deleted:
            return None
        raise OrchestratorValidationError("supervisor agent is deleted")
    return supervisor


async def _validate_members(
    db: AnyDB, workspace_id: str, supervisor_agent_id: str | None, members: list[dict],
    drop_deleted: bool = False,
) -> list[dict]:
    """Validate the member list, returning the stored member rows.

    With ``drop_deleted`` a member whose agent was deleted is dropped
    from the list instead of raising: update flows send the stored
    member list back, and a member deleted since the last edit must
    not block the update. Dropping every member is still refused: an
    orchestrator needs at least one member agent.
    """
    if not isinstance(members, list) or not members:
        raise OrchestratorValidationError("an orchestrator needs at least one member agent")
    if len(members) > MAX_MEMBERS:
        raise OrchestratorValidationError(f"an orchestrator has at most {MAX_MEMBERS} members")
    seen: set[str] = set()
    taken_names: set[str] = set()
    validated: list[dict] = []
    for index, member in enumerate(members):
        if not isinstance(member, dict):
            raise OrchestratorValidationError("each member must be an object with agent_id and role")
        agent_id = str(member.get("agent_id") or "")
        role = str(member.get("role") or "").strip()
        if not agent_id:
            raise OrchestratorValidationError("each member needs an agent_id")
        if not role:
            raise OrchestratorValidationError("each member needs a role, e.g. researcher or writer")
        if supervisor_agent_id and agent_id == str(supervisor_agent_id):
            raise OrchestratorValidationError("the supervisor cannot also be a member of its own orchestrator")
        if agent_id in seen:
            raise OrchestratorValidationError(f"agent {agent_id} is listed twice as a member")
        seen.add(agent_id)
        agent = _agent_row(db, agent_id)
        if agent is None or str(agent.get("workspace_id") or "") != str(workspace_id):
            # Naming an orchestrator is nesting, and nesting stays
            # refused: say so plainly instead of "not found".
            nested = await get_orchestrator_by_id(db, agent_id)
            if nested is not None and str(nested.get("workspace_id") or "") == str(workspace_id):
                raise OrchestratorValidationError(
                    "an orchestrator cannot be a member of another orchestrator: members must be agents"
                )
            raise OrchestratorValidationError(f"member agent {agent_id} not found in this workspace")
        if agent.get("deleted_at"):
            if drop_deleted:
                continue
            raise OrchestratorValidationError(f"member agent '{agent.get('name')}' is deleted")
        validated.append({
            "agent_id": agent_id,
            "agent_name": agent.get("name"),
            "role": role,
            "description": str(member.get("description") or agent.get("description") or ""),
            "tool_name": delegate_tool_name(agent.get("name") or "member", taken_names),
            "order": index,
        })
    if not validated:
        raise OrchestratorValidationError("an orchestrator needs at least one member agent")
    # A dropped member leaves a gap in the input order: re-number so
    # the stored order stays contiguous (order is the sequential run
    # order). For a list with no drops this is a no-op.
    for index, member in enumerate(validated):
        member["order"] = index
    return validated


def _validate_caps(max_handoffs, max_retries_per_member) -> tuple[int, int]:
    try:
        handoffs = int(max_handoffs) if max_handoffs is not None else DEFAULT_MAX_HANDOFFS
    except (TypeError, ValueError):
        raise OrchestratorValidationError("max_handoffs must be a number")
    if not MIN_HANDOFFS <= handoffs <= MAX_HANDOFFS:
        raise OrchestratorValidationError(f"max_handoffs must be between {MIN_HANDOFFS} and {MAX_HANDOFFS}")
    try:
        retries = int(max_retries_per_member) if max_retries_per_member is not None else DEFAULT_MAX_RETRIES_PER_MEMBER
    except (TypeError, ValueError):
        raise OrchestratorValidationError("max_retries_per_member must be a number")
    if not 0 <= retries <= 3:
        raise OrchestratorValidationError("max_retries_per_member must be between 0 and 3")
    return handoffs, retries


async def create_orchestrator(
    db: AnyDB,
    workspace_id: str,
    name: str,
    members: list[dict],
    supervisor_agent_id: str | None = None,
    description: str | None = None,
    strategy: str = "supervisor",
    max_handoffs: int | None = None,
    max_retries_per_member: int | None = None,
    created_by: str | None = None,
) -> dict:
    """Create an orchestrator after validating every agent it names."""
    from app.services import hosted_service

    hosted_service.check_creation_cap(db, str(workspace_id), "orchestrators")
    if not (name or "").strip():
        raise OrchestratorValidationError("an orchestrator needs a name")
    strategy_value = _validate_strategy(strategy)
    supervisor = await _validate_supervisor(db, workspace_id, supervisor_agent_id, strategy_value)
    validated_members = await _validate_members(db, workspace_id, supervisor_agent_id, members)
    handoffs, retries = _validate_caps(max_handoffs, max_retries_per_member)
    orchestrator = stamp({
        "workspace_id": str(workspace_id),
        "name": name.strip(),
        "description": description or None,
        "supervisor_agent_id": str(supervisor_agent_id) if supervisor_agent_id else None,
        "supervisor_agent_name": supervisor.get("name") if supervisor else None,
        "members": validated_members,
        "strategy": strategy_value,
        "max_handoffs": handoffs,
        "max_retries_per_member": retries,
        "created_by": str(created_by) if created_by else None,
        "deleted_at": None,
    })
    db.add(ORCHESTRATORS, orchestrator)
    return orchestrator


async def refresh_members(db: AnyDB, orchestrator: dict) -> dict:
    """Refresh stored member/supervisor names from the live agents.

    Members carry a denormalized agent_name snapshot from validation
    time, so a renamed agent kept showing its old name in every list.
    A read refreshes both: live names win. A deleted member is NOT
    dropped: the card keeps showing its stored name, flagged deleted,
    so deleting agents never rewrites the orchestrator, empties its
    member list, or touches its stored strategy (which is set at
    create time, never derived from the members). A run still fails
    fast on the ghost instead of silently running the survivors.
    Same for the supervisor slot: the id and name stay as stored,
    flagged deleted. Persisted only when something changed.
    """
    workspace_id = str(orchestrator.get("workspace_id") or "")
    changed = False
    taken: set[str] = set()
    members: list[dict] = []
    for member in orchestrator.get("members") or []:
        agent = await agent_service.get_agent_by_id(db, str(member.get("agent_id") or ""))
        if agent is None or str(agent.get("workspace_id") or "") != workspace_id:
            # Deleted member: keep the stored row as the record of
            # what the orchestrator was, flagged, never dropped.
            if not member.get("deleted"):
                changed = True
            if member.get("tool_name"):
                taken.add(str(member["tool_name"]))
            members.append({**member, "deleted": True})
            continue
        name = agent.get("name")
        tool_name = delegate_tool_name(name or "member", taken)
        live = {**member, "agent_name": name, "tool_name": tool_name}
        live.pop("deleted", None)
        if (
            member.get("agent_name") != name
            or member.get("tool_name") != tool_name
            or member.get("deleted")
        ):
            changed = True
        members.append(live)
    if changed:
        for index, member in enumerate(members):
            member["order"] = index
        orchestrator["members"] = members
    supervisor_id = orchestrator.get("supervisor_agent_id")
    if supervisor_id:
        supervisor = await agent_service.get_agent_by_id(db, str(supervisor_id))
        if supervisor is None or str(supervisor.get("workspace_id") or "") != workspace_id:
            # Deleted supervisor: the id and name stay as stored,
            # flagged, so the card keeps showing who it was.
            if not orchestrator.get("supervisor_deleted"):
                orchestrator["supervisor_deleted"] = True
                changed = True
        elif (
            orchestrator.get("supervisor_agent_name") != supervisor.get("name")
            or orchestrator.get("supervisor_deleted")
        ):
            orchestrator["supervisor_agent_name"] = supervisor.get("name")
            orchestrator.pop("supervisor_deleted", None)
            changed = True
    if changed:
        db.set(ORCHESTRATORS, orchestrator["id"], orchestrator)
    return orchestrator


async def get_orchestrator_by_id(db: AnyDB, orchestrator_id: str) -> dict | None:
    orchestrator = db.get(ORCHESTRATORS, str(orchestrator_id))
    if orchestrator is None or orchestrator.get("deleted_at"):
        return None
    return await refresh_members(db, orchestrator)


async def get_orchestrator_by_name(db: AnyDB, workspace_id: str, name: str) -> dict | None:
    rows = [
        r for r in db.query(ORCHESTRATORS, "workspace_id", str(workspace_id))
        if not r.get("deleted_at") and (r.get("name") or "").lower() == (name or "").lower()
    ]
    return rows[0] if rows else None


async def list_workspace_orchestrators(
    db: AnyDB, workspace_id: str, page: int = 1, page_size: int = 50
) -> tuple[list[dict], int]:
    rows = [
        r for r in db.query(ORCHESTRATORS, "workspace_id", str(workspace_id))
        if not r.get("deleted_at")
    ]
    rows.sort(key=lambda r: (r.get("updated_at") or "", r.get("created_at") or ""), reverse=True)
    total = len(rows)
    start = (page - 1) * page_size
    page_rows = rows[start : start + page_size]
    return [await refresh_members(db, row) for row in page_rows], total


async def update_orchestrator(db: AnyDB, orchestrator: dict, patch: dict) -> dict:
    """Update an orchestrator. Members, supervisor and strategy are re-validated when given.

    Deleted agents are dropped, not refused: an edit flow sends the
    stored member list back, and an agent deleted since the last edit
    must not block the update. A deleted supervisor is dropped the
    same way, but the strategy is never changed for it: a
    supervisor-strategy orchestrator keeps its strategy, stays
    flagged (``supervisor_deleted``), and a run fails clearly with
    "supervisor deleted, rebind a supervisor" until a live supervisor
    is bound. Binding a live supervisor clears the flag.
    """
    workspace_id = str(orchestrator.get("workspace_id") or "")
    strategy_value = _validate_strategy(patch.get("strategy", orchestrator.get("strategy")))
    supervisor_id = patch.get("supervisor_agent_id", orchestrator.get("supervisor_agent_id"))
    members_in = patch.get("members", orchestrator.get("members") or [])
    if "supervisor_agent_id" in patch or "members" in patch or "strategy" in patch:
        # A supervisor whose agent was deleted is dropped, not
        # refused: the orchestrator keeps its strategy and stays
        # flagged until a live supervisor is bound. The raw row is
        # read here because get_agent_by_id hides deleted agents.
        supervisor_dropped = False
        if supervisor_id:
            existing = _agent_row(db, supervisor_id)
            if (
                existing is not None
                and str(existing.get("workspace_id") or "") == workspace_id
                and existing.get("deleted_at")
            ):
                supervisor_dropped = True
        supervisor = await _validate_supervisor(
            db, workspace_id, supervisor_id, strategy_value,
            drop_deleted=True,
            allow_missing=supervisor_dropped or bool(orchestrator.get("supervisor_deleted")),
        )
        effective_supervisor_id = str(supervisor["id"]) if supervisor else None
        orchestrator["supervisor_agent_id"] = effective_supervisor_id
        orchestrator["supervisor_agent_name"] = supervisor.get("name") if supervisor else None
        if supervisor is not None:
            orchestrator.pop("supervisor_deleted", None)
        elif supervisor_dropped:
            orchestrator["supervisor_deleted"] = True
        # Stored members carry agent_name/tool_name/order; re-validation
        # needs the raw shape, so strip the derived fields before validating.
        raw_members = [
            {"agent_id": m.get("agent_id"), "role": m.get("role"), "description": m.get("description")}
            for m in members_in
        ]
        orchestrator["members"] = await _validate_members(
            db, workspace_id, effective_supervisor_id, raw_members, drop_deleted=True
        )
    orchestrator["strategy"] = strategy_value
    if "name" in patch:
        if not (patch.get("name") or "").strip():
            raise OrchestratorValidationError("an orchestrator needs a name")
        orchestrator["name"] = patch["name"].strip()
    if "description" in patch:
        orchestrator["description"] = patch.get("description") or None
    handoffs, retries = _validate_caps(
        patch.get("max_handoffs", orchestrator.get("max_handoffs")),
        patch.get("max_retries_per_member", orchestrator.get("max_retries_per_member")),
    )
    orchestrator["max_handoffs"] = handoffs
    orchestrator["max_retries_per_member"] = retries
    orchestrator["updated_at"] = now_iso()
    db.set(ORCHESTRATORS, orchestrator["id"], orchestrator)
    return orchestrator


async def delete_orchestrator(db: AnyDB, orchestrator: dict) -> None:
    orchestrator["deleted_at"] = now_iso()
    db.set(ORCHESTRATORS, orchestrator["id"], orchestrator)
