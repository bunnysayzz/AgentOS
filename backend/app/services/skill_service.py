"""Skill from success: save a completed run as a reusable skill.

A skill captures what made a run work: the agent instructions, the
model, the bound tools and the example input that succeeded. It is
workspace scoped, listed next to the curated templates, and one
click turns it back into an agent. Secrets never ride along: the
captured config is scrubbed of secret references and injected
secret ids, and tool bindings keep ids only, never credentials.
"""

import copy
import re

from app.core.collections import AGENTS, AGENT_SKILLS, RUNS
from app.core.db import AnyDB, stamp

_SECRET_KEY_HINTS = (
    "api_key", "apikey", "token", "secret", "password", "passwd",
    "auth", "credential", "private_key",
)
_SECRET_REF = re.compile(r"\{\{\s*secret[.:][^}]*\}\}", re.IGNORECASE)


class SkillError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        self.message = message
        self.status_code = status_code
        super().__init__(self.message)


def scrub_config(value):
    """Deep copy with secret-looking values removed, not masked.

    A masked value would still look like config someone could run;
    a removed key is honest about what the skill does not carry.
    """
    if isinstance(value, dict):
        return {
            key: scrub_config(item)
            for key, item in value.items()
            if not any(hint in str(key).lower() for hint in _SECRET_KEY_HINTS)
        }
    if isinstance(value, list):
        return [scrub_config(item) for item in value]
    if isinstance(value, str):
        return _SECRET_REF.sub("[secret removed]", value)
    return value


def public_skill(skill: dict) -> dict:
    return {
        "id": str(skill.get("id")),
        "workspace_id": str(skill.get("workspace_id") or ""),
        "name": skill.get("name"),
        "description": skill.get("description"),
        "system_prompt": skill.get("system_prompt"),
        "model_provider": skill.get("model_provider"),
        "model_name": skill.get("model_name"),
        "tool_ids": list(skill.get("tool_ids") or []),
        "config": skill.get("config") or {},
        "example_input": skill.get("example_input"),
        "source_run_id": skill.get("source_run_id"),
        "source_agent_id": skill.get("source_agent_id"),
        "source_agent_name": skill.get("source_agent_name"),
        "created_at": skill.get("created_at"),
        "updated_at": skill.get("updated_at"),
    }


def create_skill_from_run(
    db: AnyDB, workspace_id: str, run_id: str, name: str | None = None
) -> dict:
    """Save a completed run in this workspace as a skill."""
    run = db.get(RUNS, str(run_id))
    if run is None or str(run.get("workspace_id") or "") != str(workspace_id):
        raise SkillError("Run not found", status_code=404)
    if run.get("status") != "completed":
        raise SkillError(
            "Only a completed run can be saved as a skill", status_code=400
        )
    agent = db.get(AGENTS, str(run.get("agent_id") or ""))
    if agent is None or str(agent.get("workspace_id") or "") != str(workspace_id):
        raise SkillError(
            "The agent that ran this is no longer in the workspace",
            status_code=400,
        )
    skill_name = (name or "").strip() or f"{agent.get('name') or 'Agent'} skill"
    skill = stamp({
        "workspace_id": str(workspace_id),
        "name": skill_name[:256],
        "description": agent.get("description"),
        "system_prompt": _SECRET_REF.sub(
            "[secret removed]", str(agent.get("system_prompt") or "")
        ) or None,
        "model_provider": agent.get("model_provider") or "openai",
        "model_name": agent.get("model_name"),
        "temperature": agent.get("temperature"),
        "max_tokens": agent.get("max_tokens"),
        "tool_ids": list(agent.get("tool_ids") or []),
        "config": scrub_config(copy.deepcopy(agent.get("config") or {})),
        "example_input": run.get("input"),
        "source_run_id": str(run_id),
        "source_agent_id": str(agent.get("id")),
        "source_agent_name": agent.get("name"),
    })
    db.add(AGENT_SKILLS, skill)
    return public_skill(skill)


def list_skills(db: AnyDB, workspace_id: str) -> list[dict]:
    rows = [
        r for r in db.query(AGENT_SKILLS, "workspace_id", str(workspace_id))
        if not r.get("deleted_at")
    ]
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return [public_skill(r) for r in rows]


def get_skill(db: AnyDB, workspace_id: str, skill_id: str) -> dict | None:
    skill = db.get(AGENT_SKILLS, str(skill_id))
    if skill is None or skill.get("deleted_at"):
        return None
    if str(skill.get("workspace_id") or "") != str(workspace_id):
        return None
    return skill


def delete_skill(db: AnyDB, workspace_id: str, skill_id: str) -> bool:
    skill = get_skill(db, workspace_id, skill_id)
    if skill is None:
        return False
    db.delete(AGENT_SKILLS, str(skill_id))
    return True


async def create_agent_from_skill(
    db: AnyDB, workspace_id: str, skill_id: str, name: str | None = None
) -> dict:
    """Turn a saved skill back into a runnable agent."""
    from app.schemas.agent import AgentCreate
    from app.services import agent_service

    skill = get_skill(db, workspace_id, skill_id)
    if skill is None:
        raise SkillError("Skill not found", status_code=404)
    # Tools deleted since the skill was saved are dropped with a
    # warning on the new agent, not a hard failure that makes the
    # whole skill unusable.
    from app.services import tool_registry

    kept_tools: list[str] = []
    dropped_tools: list[str] = []
    for ref in skill.get("tool_ids") or []:
        tool = await tool_registry.resolve_tool(
            db, str(workspace_id), str(ref)
        )
        if tool is None and not str(ref).startswith("mcp:"):
            dropped_tools.append(str(ref))
        else:
            kept_tools.append(str(ref))
    agent_in = AgentCreate(
        name=(name or "").strip() or str(skill.get("name") or "Skill agent"),
        description=skill.get("description"),
        system_prompt=skill.get("system_prompt"),
        model_provider=skill.get("model_provider") or "openai",
        model_name=skill.get("model_name") or "gpt-4o",
        temperature=skill.get("temperature") or 0.7,
        max_tokens=skill.get("max_tokens") or 4096,
        config=copy.deepcopy(skill.get("config") or {}),
        tool_ids=kept_tools,
    )
    agent = await agent_service.create_agent(db, str(workspace_id), agent_in)
    if dropped_tools:
        agent["clone_warnings"] = [
            f"Tool {ref} no longer exists in this workspace and was "
            "not bound to the new agent."
            for ref in dropped_tools
        ]
    return agent
