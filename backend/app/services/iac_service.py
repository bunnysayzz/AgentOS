"""Infrastructure as Code service - YAML export/import for agents, workflows, prompts."""

from app.core import deployment
from app.core.db import FirestoreDB, now_iso, stamp
from app.services.tool_service import is_valid_tool_row

AGENTS = "agents"
WORKFLOWS = "workflows"
PROMPTS = "prompts"
PROMPT_VERSIONS = "prompt_versions"
TOOLS = "tools"
IAC_VERSION = "1.0"


def export_workspace_as_iac(db: FirestoreDB, workspace_id: str) -> dict:
    """Export all workspace resources as IaC manifest.

    Tools use the same rule as the Tools page (tool_service
    list/count_workspace_tools): workspace tools plus public tools, active
    rows only, invalid rows skipped. The export used to query by
    workspace_id only, so a workspace whose tools are all public builtins
    exported Tools 0 while the Tools page listed 7.
    """
    agents = [a for a in db.query(AGENTS, "workspace_id", workspace_id) if not a.get("deleted_at")]
    workflows = [w for w in db.query(WORKFLOWS, "workspace_id", workspace_id) if not w.get("deleted_at")]
    prompts = [p for p in db.query(PROMPTS, "workspace_id", workspace_id) if not p.get("deleted_at")]
    tools = [
        t for t in db.query(TOOLS)
        if t.get("is_active") and not t.get("deleted_at")
        and (str(t.get("workspace_id") or "") == str(workspace_id) or t.get("is_public"))
        and is_valid_tool_row(t)
    ]
    
    return {
        "agentos_version": IAC_VERSION,
        "exported_at": now_iso(),
        "workspace_id": workspace_id,
        "resources": {
            "agents": [_export_agent(a) for a in agents],
            "workflows": [_export_workflow(w) for w in workflows],
            "prompts": [_export_prompt(p) for p in prompts],
            "tools": [_export_tool(t) for t in tools],
        },
        "summary": {
            "agents": len(agents),
            "workflows": len(workflows),
            "prompts": len(prompts),
            "tools": len(tools),
        },
    }


def _export_agent(agent: dict) -> dict:
    """Export an agent as IaC-friendly dict."""
    return {
        "name": agent.get("name"),
        "description": agent.get("description"),
        "system_prompt": agent.get("system_prompt"),
        "prompt_id": agent.get("prompt_id"),
        "prompt_version": agent.get("prompt_version"),
        "model_name": agent.get("model_name"),
        "model_provider": agent.get("model_provider"),
        "temperature": agent.get("temperature", 0.7),
        "max_tokens": agent.get("max_tokens", 4096),
        "tool_refs": agent.get("tool_ids", []),
    }


def _export_workflow(workflow: dict) -> dict:
    """Export a workflow as IaC-friendly dict."""
    return {
        "name": workflow.get("name"),
        "description": workflow.get("description"),
        "trigger_type": workflow.get("trigger_type", "manual"),
        "schedule_cron": workflow.get("schedule_cron"),
        "dag_definition": workflow.get("dag_definition"),
    }


def _export_prompt(prompt: dict) -> dict:
    """Export a prompt as IaC-friendly dict."""
    return {
        "name": prompt.get("name"),
        "slug": prompt.get("slug"),
        "content": prompt.get("content"),
        "prompt_type": prompt.get("prompt_type", "system"),
        "variables": prompt.get("variables"),
        "version": prompt.get("version", 1),
    }


def _export_tool(tool: dict) -> dict:
    """Export a tool as IaC-friendly dict.

    ``is_public`` marks tools that exist globally (the seeded builtins):
    import skips them instead of duplicating one copy per workspace, and
    agent tool_refs resolve to the existing public row.
    """
    return {
        "name": tool.get("name"),
        "slug": tool.get("slug"),
        "description": tool.get("description"),
        "tool_type": tool.get("tool_type"),
        "config": tool.get("config"),
        "is_public": bool(tool.get("is_public")),
    }


def import_iac_to_workspace(
    db: FirestoreDB,
    workspace_id: str,
    manifest: dict,
    dry_run: bool = False,
) -> dict:
    """Import an IaC manifest into a workspace."""
    version = manifest.get("agentos_version", "1.0")
    if version != IAC_VERSION:
        return {"success": False, "error": f"Unsupported IaC version: {version}"}
    
    resources = manifest.get("resources", {})
    imported = {"agents": 0, "workflows": 0, "prompts": 0, "tools": 0}
    errors = []
    
    if dry_run:
        return {
            "success": True,
            "dry_run": True,
            # Public tools already exist on the instance, so importing
            # them creates nothing: only workspace tools would be made.
            "would_import": {
                "agents": len(resources.get("agents", [])),
                "workflows": len(resources.get("workflows", [])),
                "prompts": len(resources.get("prompts", [])),
                "tools": len([t for t in resources.get("tools", []) if not t.get("is_public")]),
            },
        }
    
    # Import tools first (agents may reference them). Each resource is
    # stamped like the canonical create_* services (UUID id, timestamps) and
    # carries every field the API response schemas require, so imported
    # resources are indistinguishable from locally created ones.
    tool_id_map = {}
    for tool_data in resources.get("tools", []):
        # A public tool already exists on the instance: re-creating it
        # would leave a duplicate in every workspace the manifest is
        # imported into. Map the slug to the existing public row instead,
        # so agent tool_refs still resolve to a real tool.
        if tool_data.get("is_public"):
            existing = next(
                (r for r in db.query(TOOLS)
                 if r.get("is_public") and r.get("slug") == tool_data.get("slug")),
                None,
            )
            if existing:
                tool_id_map[tool_data.get("slug", "")] = existing["id"]
            else:
                errors.append(
                    f"Tool '{tool_data.get('name')}': public tool not found on this instance, skipped"
                )
            continue
        try:
            tool = stamp({
                "workspace_id": workspace_id,
                "name": tool_data.get("name"),
                "slug": tool_data.get("slug"),
                "description": tool_data.get("description"),
                "tool_type": tool_data.get("tool_type", "custom"),
                "source": None,
                "schema_definition": None,
                "parameters": None,
                "auth_type": "none",
                "auth_config": None,
                "is_public": False,
                "is_active": True,
                "version": 1,
                "tags": None,
            })
            db.add(TOOLS, tool)
            tool_id_map[tool_data.get("slug", "")] = tool["id"]
            imported["tools"] += 1
        except Exception as e:
            errors.append(f"Tool '{tool_data.get('name')}': {str(e)}")
    
    # Import prompts (with a matching prompt_version so rendering works)
    for prompt_data in resources.get("prompts", []):
        try:
            version_num = int(prompt_data.get("version", 1) or 1)
            content = prompt_data.get("content") or ""
            prompt = stamp({
                "workspace_id": workspace_id,
                "name": prompt_data.get("name"),
                "slug": prompt_data.get("slug"),
                "description": None,
                "prompt_type": prompt_data.get("prompt_type", "template"),
                "is_public": False,
                "tags": None,
                "current_version": version_num,
            })
            db.add(PROMPTS, prompt)
            db.add(PROMPT_VERSIONS, stamp({
                "prompt_id": prompt["id"],
                "version": version_num,
                "content": content,
                "template_variables": prompt_data.get("variables") or [],
                "commit_message": "Imported from IaC manifest",
                "token_count": len(content) // 4,
                "char_count": len(content),
            }))
            imported["prompts"] += 1
        except Exception as e:
            errors.append(f"Prompt '{prompt_data.get('name')}': {str(e)}")
    
    # Import workflows
    for wf_data in resources.get("workflows", []):
        try:
            workflow = stamp({
                "workspace_id": workspace_id,
                "name": wf_data.get("name"),
                "description": wf_data.get("description"),
                "dag_definition": wf_data.get("dag_definition"),
                "trigger_type": wf_data.get("trigger_type", "manual"),
                "trigger_config": None,
                "schedule_cron": wf_data.get("schedule_cron"),
                "timeout_seconds": None,
                "status": "active",
                "version": 1,
            })
            db.add(WORKFLOWS, workflow)
            imported["workflows"] += 1
        except Exception as e:
            errors.append(f"Workflow '{wf_data.get('name')}': {str(e)}")
    
    # Import agents (resolve tool refs)
    for agent_data in resources.get("agents", []):
        try:
            tool_refs = agent_data.get("tool_refs", [])
            resolved_tools = [tool_id_map.get(ref, ref) for ref in tool_refs]
            
            agent = stamp({
                "workspace_id": workspace_id,
                "name": agent_data.get("name"),
                "description": agent_data.get("description"),
                "system_prompt": agent_data.get("system_prompt"),
                "prompt_id": agent_data.get("prompt_id"),
                "prompt_version": agent_data.get("prompt_version"),
                "model_provider": agent_data.get("model_provider") or "openai",
                "model_name": agent_data.get("model_name") or deployment.resolve_default_model(db),
                "temperature": agent_data.get("temperature", 0.7),
                "max_tokens": agent_data.get("max_tokens", 4096),
                "config": None,
                "tool_ids": resolved_tools,
                "status": "active",
                "version": 1,
                "published": False,
                "published_at": None,
                "cloned_from": None,
            })
            db.add(AGENTS, agent)
            imported["agents"] += 1
        except Exception as e:
            errors.append(f"Agent '{agent_data.get('name')}': {str(e)}")
    
    return {
        "success": len(errors) == 0,
        "imported": imported,
        "errors": errors,
    }
