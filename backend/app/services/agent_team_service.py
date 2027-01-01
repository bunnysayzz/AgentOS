"""Agent team CRUD (Phase 5 supervisor).

A Team is a supervisor agent plus member agents with roles. This file
only stores and validates teams; the run loop lives in
``supervisor_service``.

Naming note: ``team_service.py`` in this codebase is the workspace
invites / RBAC service from Phase 4, so this file is
``agent_team_service.py`` on purpose. Same for the API module:
``api/teams.py`` (agent teams) vs ``api/team.py`` (workspace team).

Validation, all fail-fast at create/update time so a run never starts
with a broken team:

- routing_mode must be "supervisor". Sequential and parallel are P1
  and are refused here instead of stored as if they worked.
- the supervisor agent must exist in the workspace.
- 1 to 10 members, each an agent in the same workspace, each listed
  once, none of them the supervisor (a supervisor cannot delegate to
  itself: that is a one-agent loop, not a team).
- every member has a non-empty role.
- each member gets a stable delegate tool name, ``delegate_to_<slug>``,
  derived from its agent name and made unique inside the team.
"""

import re

from app.core.collections import AGENT_TEAMS
from app.core.db import AnyDB, now_iso, stamp
from app.services import agent_service

MAX_MEMBERS = 10
MIN_HANDOFFS = 1
MAX_HANDOFFS = 25
DEFAULT_MAX_HANDOFFS = 10
DEFAULT_MAX_RETRIES_PER_MEMBER = 1


class TeamValidationError(ValueError):
    """A team definition is invalid. The API maps this to a 400."""


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", (text or "").strip().lower()).strip("_")
    return slug or "member"


def delegate_tool_name(agent_name: str, taken: set[str]) -> str:
    """Stable ``delegate_to_<slug>`` name, unique inside the team."""
    base = "delegate_to_" + _slug(agent_name)
    name = base
    suffix = 2
    while name in taken:
        name = f"{base}_{suffix}"
        suffix += 1
    taken.add(name)
    return name


def public_team(team: dict) -> dict:
    """The team shape the API returns."""
    return {
        "id": str(team["id"]),
        "workspace_id": str(team.get("workspace_id") or ""),
        "name": team.get("name"),
        "description": team.get("description"),
        "supervisor_agent_id": str(team.get("supervisor_agent_id") or ""),
        "members": list(team.get("members") or []),
        "routing_mode": team.get("routing_mode") or "supervisor",
        "max_handoffs": team.get("max_handoffs") or DEFAULT_MAX_HANDOFFS,
        "max_retries_per_member": team.get("max_retries_per_member", DEFAULT_MAX_RETRIES_PER_MEMBER),
        "created_by": team.get("created_by"),
        "created_at": team.get("created_at"),
        "updated_at": team.get("updated_at"),
    }


async def _validate_members(
    db: AnyDB, workspace_id: str, supervisor_agent_id: str, members: list[dict]
) -> list[dict]:
    if not isinstance(members, list) or not members:
        raise TeamValidationError("a team needs at least one member agent")
    if len(members) > MAX_MEMBERS:
        raise TeamValidationError(f"a team has at most {MAX_MEMBERS} members")
    seen: set[str] = set()
    taken_names: set[str] = set()
    validated: list[dict] = []
    for member in members:
        if not isinstance(member, dict):
            raise TeamValidationError("each member must be an object with agent_id and role")
        agent_id = str(member.get("agent_id") or "")
        role = str(member.get("role") or "").strip()
        if not agent_id:
            raise TeamValidationError("each member needs an agent_id")
        if not role:
            raise TeamValidationError("each member needs a role, e.g. researcher or writer")
        if agent_id == str(supervisor_agent_id):
            raise TeamValidationError("the supervisor cannot also be a member of its own team")
        if agent_id in seen:
            raise TeamValidationError(f"agent {agent_id} is listed twice as a member")
        seen.add(agent_id)
        agent = await agent_service.get_agent_by_id(db, agent_id)
        if agent is None or str(agent.get("workspace_id") or "") != str(workspace_id):
            raise TeamValidationError(f"member agent {agent_id} not found in this workspace")
        if agent.get("deleted_at"):
            raise TeamValidationError(f"member agent '{agent.get('name')}' is deleted")
        validated.append({
            "agent_id": agent_id,
            "agent_name": agent.get("name"),
            "role": role,
            "description": str(member.get("description") or agent.get("description") or ""),
            "tool_name": delegate_tool_name(agent.get("name") or "member", taken_names),
        })
    return validated


def _validate_caps(max_handoffs, max_retries_per_member) -> tuple[int, int]:
    try:
        handoffs = int(max_handoffs) if max_handoffs is not None else DEFAULT_MAX_HANDOFFS
    except (TypeError, ValueError):
        raise TeamValidationError("max_handoffs must be a number")
    if not MIN_HANDOFFS <= handoffs <= MAX_HANDOFFS:
        raise TeamValidationError(f"max_handoffs must be between {MIN_HANDOFFS} and {MAX_HANDOFFS}")
    try:
        retries = int(max_retries_per_member) if max_retries_per_member is not None else DEFAULT_MAX_RETRIES_PER_MEMBER
    except (TypeError, ValueError):
        raise TeamValidationError("max_retries_per_member must be a number")
    if not 0 <= retries <= 3:
        raise TeamValidationError("max_retries_per_member must be between 0 and 3")
    return handoffs, retries


async def create_team(
    db: AnyDB,
    workspace_id: str,
    name: str,
    supervisor_agent_id: str,
    members: list[dict],
    description: str | None = None,
    routing_mode: str = "supervisor",
    max_handoffs: int | None = None,
    max_retries_per_member: int | None = None,
    created_by: str | None = None,
) -> dict:
    """Create a team after validating every agent it names."""
    from app.services import hosted_service

    hosted_service.check_creation_cap(db, str(workspace_id), "teams")
    if not (name or "").strip():
        raise TeamValidationError("a team needs a name")
    if (routing_mode or "supervisor") != "supervisor":
        raise TeamValidationError(
            f"routing mode '{routing_mode}' is not implemented yet: "
            "only supervisor routing exists, sequential and parallel come later"
        )
    supervisor = await agent_service.get_agent_by_id(db, str(supervisor_agent_id))
    if supervisor is None or str(supervisor.get("workspace_id") or "") != str(workspace_id):
        raise TeamValidationError("supervisor agent not found in this workspace")
    if supervisor.get("deleted_at"):
        raise TeamValidationError("supervisor agent is deleted")
    validated_members = await _validate_members(db, workspace_id, supervisor_agent_id, members)
    handoffs, retries = _validate_caps(max_handoffs, max_retries_per_member)
    team = stamp({
        "workspace_id": str(workspace_id),
        "name": name.strip(),
        "description": description or None,
        "supervisor_agent_id": str(supervisor_agent_id),
        "supervisor_agent_name": supervisor.get("name"),
        "members": validated_members,
        "routing_mode": "supervisor",
        "max_handoffs": handoffs,
        "max_retries_per_member": retries,
        "created_by": str(created_by) if created_by else None,
        "deleted_at": None,
    })
    db.add(AGENT_TEAMS, team)
    return team


async def refresh_members(db: AnyDB, team: dict) -> dict:
    """Refresh stored member/supervisor names from the live agents.

    Same deal as the orchestrator refresh: members carry a
    denormalized agent_name snapshot from validation time, so a rename
    showed stale names and a deleted member sat in the list until the
    next run failed on it. Live names win, deleted members drop out
    (order reindexed), and the supervisor slot clears when its agent
    is gone. Persisted only when something changed.
    """
    workspace_id = str(team.get("workspace_id") or "")
    changed = False
    taken: set[str] = set()
    members: list[dict] = []
    for member in team.get("members") or []:
        agent = await agent_service.get_agent_by_id(db, str(member.get("agent_id") or ""))
        if agent is None or str(agent.get("workspace_id") or "") != workspace_id:
            changed = True
            continue
        name = agent.get("name")
        tool_name = delegate_tool_name(name or "member", taken)
        if member.get("agent_name") != name or member.get("tool_name") != tool_name:
            changed = True
        members.append({**member, "agent_name": name, "tool_name": tool_name})
    if changed:
        for index, member in enumerate(members):
            member["order"] = index
        team["members"] = members
    supervisor_id = team.get("supervisor_agent_id")
    if supervisor_id:
        supervisor = await agent_service.get_agent_by_id(db, str(supervisor_id))
        if supervisor is None or str(supervisor.get("workspace_id") or "") != workspace_id:
            team["supervisor_agent_id"] = None
            team["supervisor_agent_name"] = None
            changed = True
        elif team.get("supervisor_agent_name") != supervisor.get("name"):
            team["supervisor_agent_name"] = supervisor.get("name")
            changed = True
    if changed:
        db.set(AGENT_TEAMS, team["id"], team)
    return team


async def get_team_by_id(db: AnyDB, team_id: str) -> dict | None:
    team = db.get(AGENT_TEAMS, str(team_id))
    if team is None or team.get("deleted_at"):
        return None
    return await refresh_members(db, team)


async def get_team_by_name(db: AnyDB, workspace_id: str, name: str) -> dict | None:
    rows = [
        r for r in db.query(AGENT_TEAMS, "workspace_id", str(workspace_id))
        if not r.get("deleted_at") and (r.get("name") or "").lower() == (name or "").lower()
    ]
    return rows[0] if rows else None


async def list_workspace_teams(
    db: AnyDB, workspace_id: str, page: int = 1, page_size: int = 50
) -> tuple[list[dict], int]:
    rows = [
        r for r in db.query(AGENT_TEAMS, "workspace_id", str(workspace_id))
        if not r.get("deleted_at")
    ]
    rows.sort(key=lambda r: (r.get("updated_at") or "", r.get("created_at") or ""), reverse=True)
    total = len(rows)
    start = (page - 1) * page_size
    page_rows = rows[start : start + page_size]
    return [await refresh_members(db, row) for row in page_rows], total


async def update_team(db: AnyDB, team: dict, patch: dict) -> dict:
    """Update a team. Members and supervisor are re-validated when given."""
    workspace_id = str(team.get("workspace_id") or "")
    if "routing_mode" in patch and (patch.get("routing_mode") or "supervisor") != "supervisor":
        raise TeamValidationError(
            f"routing mode '{patch.get('routing_mode')}' is not implemented yet: "
            "only supervisor routing exists"
        )
    supervisor_id = str(patch.get("supervisor_agent_id") or team.get("supervisor_agent_id") or "")
    members_in = patch.get("members", team.get("members") or [])
    if "supervisor_agent_id" in patch or "members" in patch:
        supervisor = await agent_service.get_agent_by_id(db, supervisor_id)
        if supervisor is None or str(supervisor.get("workspace_id") or "") != str(workspace_id):
            raise TeamValidationError("supervisor agent not found in this workspace")
        team["supervisor_agent_id"] = supervisor_id
        team["supervisor_agent_name"] = supervisor.get("name")
        # Stored members carry agent_name/tool_name; re-validation needs
        # the raw shape, so strip the derived fields before validating.
        raw_members = [
            {"agent_id": m.get("agent_id"), "role": m.get("role"), "description": m.get("description")}
            for m in members_in
        ]
        team["members"] = await _validate_members(db, workspace_id, supervisor_id, raw_members)
    if "name" in patch:
        if not (patch.get("name") or "").strip():
            raise TeamValidationError("a team needs a name")
        team["name"] = patch["name"].strip()
    if "description" in patch:
        team["description"] = patch.get("description") or None
    handoffs, retries = _validate_caps(
        patch.get("max_handoffs", team.get("max_handoffs")),
        patch.get("max_retries_per_member", team.get("max_retries_per_member")),
    )
    team["max_handoffs"] = handoffs
    team["max_retries_per_member"] = retries
    team["updated_at"] = now_iso()
    db.set(AGENT_TEAMS, team["id"], team)
    return team


async def delete_team(db: AnyDB, team: dict) -> None:
    team["deleted_at"] = now_iso()
    db.set(AGENT_TEAMS, team["id"], team)
