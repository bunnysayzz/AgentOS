"""Portable export / import for agents, workflows, prompts and tools.

The manifest is our own versioned shape. Two rules carry the feature:

- Secrets never leave in an export. Fields are allowlisted per
  resource, then anything secret-shaped that still slipped into a
  free-form config (an auth header in a tool config, a key pasted
  into a prompt) is stripped and named in ``secrets_stripped`` so
  the owner sees exactly what was held back. Import strips again,
  because a manifest from elsewhere is untrusted input.
- References travel by slug, never by source-instance id. Import
  resolves each ref against the manifest itself and the target
  workspace, and reports every ref it cannot resolve in
  ``broken_refs`` instead of silently keeping a foreign id that
  points at nothing (or worse, at another workspace's row).
  Imported agents land unpublished and imported workflows land
  inactive: an import never publishes, schedules or spends.
"""

from __future__ import annotations

import copy
import re

from app.core import deployment
from app.core.collections import AGENTS, PROMPT_VERSIONS, PROMPTS, TOOLS, WORKFLOWS
from app.core.db import AnyDB, now_iso, stamp
from app.services.tool_service import is_valid_tool_row

IAC_VERSION = "1.0"

_SECRET_KEY_RE = re.compile(
    r"(api[_-]?key|secret|token|password|passwd|authorization|credential"
    r"|private[_-]?key|access[_-]?key|client[_-]?secret|webhook[_-]?secret"
    r"|encrypted[_-]?value|auth[_-]?config|cookie)",
    re.IGNORECASE,
)
_SECRET_VALUE_RE = re.compile(
    r"(sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|AKIA[A-Z0-9]{16}|xox[baprs]-[A-Za-z0-9-]{10,}|Bearer\s+[A-Za-z0-9._-]{16,})"
)

MAX_MANIFEST_ITEMS = 500


def strip_secrets(value, path: str, stripped: list[dict]):
    """Deep-copy ``value`` with secret-shaped keys/values removed.

    Every removal is recorded as {path, field} so the export and
    import reports can name what was held back.
    """
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            key_path = f"{path}.{key}" if path else str(key)
            if _SECRET_KEY_RE.search(str(key)):
                if item not in (None, "", {}, []):
                    stripped.append({"path": key_path, "field": str(key)})
                continue
            out[key] = strip_secrets(item, key_path, stripped)
        return out
    if isinstance(value, list):
        return [
            strip_secrets(item, f"{path}[{i}]", stripped)
            for i, item in enumerate(value)
        ]
    if isinstance(value, str) and _SECRET_VALUE_RE.search(value):
        stripped.append({"path": path, "field": path.rsplit(".", 1)[-1]})
        return _SECRET_VALUE_RE.sub("[stripped]", value)
    return value


def export_workspace_as_iac(db: AnyDB, workspace_id: str) -> dict:
    """Export all workspace resources as a portable manifest.

    Tools use the same rule as the Tools page: workspace tools plus
    public tools, active rows only, invalid rows skipped.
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
    tool_by_id = {str(t["id"]): t for t in tools}
    prompt_by_id = {str(p["id"]): p for p in prompts}

    stripped: list[dict] = []
    references: list[dict] = []
    exported_agents = []
    for agent in agents:
        exported_agents.append(
            _export_agent(agent, tool_by_id, prompt_by_id, stripped, references)
        )
    exported_workflows = [
        _export_workflow(w, stripped, references) for w in workflows
    ]
    exported_prompts = [
        _export_prompt(db, p, stripped) for p in prompts
    ]
    exported_tools = [_export_tool(t, stripped, references) for t in tools]

    return {
        "agentos_version": IAC_VERSION,
        "exported_at": now_iso(),
        "workspace_id": workspace_id,
        "resources": {
            "agents": exported_agents,
            "workflows": exported_workflows,
            "prompts": exported_prompts,
            "tools": exported_tools,
        },
        "summary": {
            "agents": len(agents),
            "workflows": len(workflows),
            "prompts": len(prompts),
            "tools": len(tools),
        },
        "secrets_stripped": stripped,
        "references": references,
    }


def _export_agent(agent, tool_by_id, prompt_by_id, stripped, references) -> dict:
    name = agent.get("name")
    tool_refs = []
    for tool_id in agent.get("tool_ids") or []:
        tool = tool_by_id.get(str(tool_id))
        if tool is not None and tool.get("slug"):
            tool_refs.append(tool["slug"])
            references.append({"kind": "tool", "name": name, "ref": tool["slug"]})
        else:
            # A tool id with no exportable row is a broken ref in the
            # source workspace. Name it, do not export the raw id.
            references.append(
                {"kind": "tool", "name": name, "ref": str(tool_id), "broken": True}
            )
    prompt_ref = None
    if agent.get("prompt_id"):
        prompt = prompt_by_id.get(str(agent["prompt_id"]))
        if prompt is not None and prompt.get("slug"):
            prompt_ref = prompt["slug"]
            references.append({"kind": "prompt", "name": name, "ref": prompt_ref})
        else:
            references.append(
                {"kind": "prompt", "name": name,
                 "ref": str(agent["prompt_id"]), "broken": True}
            )
    if agent.get("model_provider"):
        references.append(
            {"kind": "provider", "name": name, "ref": agent["model_provider"]}
        )
    return {
        "name": name,
        "description": agent.get("description"),
        "system_prompt": strip_secrets(
            agent.get("system_prompt"), f"agents.{name}.system_prompt", stripped
        ),
        "prompt_ref": prompt_ref,
        "prompt_version": agent.get("prompt_version"),
        "model_name": agent.get("model_name"),
        "model_provider": agent.get("model_provider"),
        "temperature": agent.get("temperature", 0.7),
        "max_tokens": agent.get("max_tokens", 4096),
        "config": strip_secrets(
            copy.deepcopy(agent.get("config")), f"agents.{name}.config", stripped
        ),
        "tool_refs": tool_refs,
    }


def _export_workflow(workflow, stripped, references) -> dict:
    name = workflow.get("name")
    return {
        "name": name,
        "description": workflow.get("description"),
        "trigger_type": workflow.get("trigger_type", "manual"),
        "schedule_cron": workflow.get("schedule_cron"),
        "dag_definition": strip_secrets(
            copy.deepcopy(workflow.get("dag_definition")),
            f"workflows.{name}.dag_definition", stripped,
        ),
    }


def _export_prompt(db, prompt, stripped) -> dict:
    # Content lives in prompt_versions, not on the prompt row.
    # Reading prompt["content"] exported every prompt empty.
    versions = db.query(PROMPT_VERSIONS, "prompt_id", str(prompt["id"]))
    current = prompt.get("current_version") or 1
    version_row = next(
        (v for v in versions if (v.get("version") or 0) == current), None
    ) or (max(versions, key=lambda v: v.get("version") or 0) if versions else None)
    content = (version_row or {}).get("content") or prompt.get("content") or ""
    return {
        "name": prompt.get("name"),
        "slug": prompt.get("slug"),
        "description": prompt.get("description"),
        "content": strip_secrets(
            content, f"prompts.{prompt.get('name')}.content", stripped
        ),
        "prompt_type": prompt.get("prompt_type", "system"),
        "variables": (version_row or {}).get("template_variables")
        or prompt.get("variables"),
        "version": current,
    }


def _export_tool(tool, stripped, references) -> dict:
    """Export a tool. ``auth_config`` never travels; only the fact
    that auth is needed, so import can report it as a ref to redo.
    """
    name = tool.get("name")
    auth_type = tool.get("auth_type") or "none"
    if auth_type != "none":
        references.append(
            {"kind": "tool_auth", "name": name, "ref": str(auth_type)}
        )
    return {
        "name": name,
        "slug": tool.get("slug"),
        "description": tool.get("description"),
        "tool_type": tool.get("tool_type"),
        "source": tool.get("source"),
        "schema_definition": strip_secrets(
            copy.deepcopy(tool.get("schema_definition")),
            f"tools.{name}.schema_definition", stripped,
        ),
        "parameters": strip_secrets(
            copy.deepcopy(tool.get("parameters")),
            f"tools.{name}.parameters", stripped,
        ),
        "retry_config": copy.deepcopy(tool.get("retry_config")),
        "config": strip_secrets(
            copy.deepcopy(tool.get("config")), f"tools.{name}.config", stripped
        ),
        "auth_type": auth_type,
        "needs_auth": auth_type != "none",
        "is_public": bool(tool.get("is_public")),
    }


def _existing_tools(db: AnyDB, workspace_id: str) -> dict[str, dict]:
    """Slug -> tool row for tools usable in the target workspace."""
    out: dict[str, dict] = {}
    for tool in db.query(TOOLS):
        if tool.get("deleted_at") or not tool.get("slug"):
            continue
        if str(tool.get("workspace_id") or "") == str(workspace_id) or tool.get("is_public"):
            out.setdefault(str(tool["slug"]), tool)
    return out


def _existing_prompts(db: AnyDB, workspace_id: str) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for prompt in db.query(PROMPTS, "workspace_id", workspace_id):
        if not prompt.get("deleted_at") and prompt.get("slug"):
            out.setdefault(str(prompt["slug"]), prompt)
    return out


def _dag_refs(dag) -> list[tuple[str, str]]:
    """(kind, ref) pairs a workflow DAG points at, by id-shaped keys."""
    refs: list[tuple[str, str]] = []
    if isinstance(dag, dict):
        for key, value in dag.items():
            if key in ("agent_id", "tool_id", "prompt_id", "workflow_id") and value:
                refs.append((key.removesuffix("_id"), str(value)))
            else:
                refs.extend(_dag_refs(value))
    elif isinstance(dag, list):
        for item in dag:
            refs.extend(_dag_refs(item))
    return refs


def analyze_import(db: AnyDB, workspace_id: str, resources: dict) -> dict:
    """Dry-run analysis: broken refs, clashes and stripped secrets.

    Pure read. The real import runs the same analysis first, so the
    report a user previews is the report they get.
    """
    broken: list[dict] = []
    warnings: list[str] = []
    stripped: list[dict] = []
    strip_secrets(copy.deepcopy(resources), "resources", stripped)

    manifest_tool_slugs = {
        str(t.get("slug")) for t in resources.get("tools", []) if t.get("slug")
    }
    manifest_prompt_slugs = {
        str(p.get("slug")) for p in resources.get("prompts", []) if p.get("slug")
    }
    existing_tools = _existing_tools(db, workspace_id)
    existing_prompts = _existing_prompts(db, workspace_id)

    for tool in resources.get("tools", []):
        if tool.get("is_public") and str(tool.get("slug")) not in existing_tools:
            broken.append({
                "kind": "tool", "name": tool.get("name"),
                "ref": tool.get("slug"),
                "reason": "public tool not found on this instance, skipped",
            })
        if tool.get("needs_auth") or (tool.get("auth_type") not in (None, "none")):
            broken.append({
                "kind": "tool_auth", "name": tool.get("name"),
                "ref": str(tool.get("auth_type")),
                "reason": "tool auth is never exported, reconnect it after import",
            })

    for agent in resources.get("agents", []):
        for ref in agent.get("tool_refs", []) or []:
            if str(ref) not in manifest_tool_slugs and str(ref) not in existing_tools:
                broken.append({
                    "kind": "tool", "name": agent.get("name"), "ref": str(ref),
                    "reason": "tool not in manifest and not in this workspace",
                })
        prompt_ref = agent.get("prompt_ref") or agent.get("prompt_id")
        if prompt_ref and str(prompt_ref) not in manifest_prompt_slugs \
                and str(prompt_ref) not in existing_prompts:
            broken.append({
                "kind": "prompt", "name": agent.get("name"),
                "ref": str(prompt_ref),
                "reason": "prompt not in manifest and not in this workspace",
            })

    known_ids = (
        {str(t["id"]) for t in existing_tools.values()}
        | {str(p["id"]) for p in existing_prompts.values()}
    )
    for workflow in resources.get("workflows", []):
        for kind, ref in _dag_refs(workflow.get("dag_definition")):
            if ref not in known_ids:
                broken.append({
                    "kind": kind, "name": workflow.get("name"), "ref": ref,
                    "reason": "workflow step points at an id from the "
                              "source instance, rebind it after import",
                })

    existing_agent_names = {
        str(a.get("name") or "").lower()
        for a in db.query(AGENTS, "workspace_id", workspace_id)
        if not a.get("deleted_at")
    }
    for agent in resources.get("agents", []):
        if str(agent.get("name") or "").lower() in existing_agent_names:
            warnings.append(
                f"Agent '{agent.get('name')}' already exists here, "
                "import creates a second one"
            )
    return {"broken_refs": broken, "warnings": warnings, "secrets_stripped": stripped}


def import_iac_to_workspace(
    db: AnyDB,
    workspace_id: str,
    manifest: dict,
    dry_run: bool = False,
) -> dict:
    """Import a portable manifest into a workspace.

    Dry run writes nothing and returns the full report. A real
    import creates tools, prompts, workflows, then agents, resolving
    slug refs to the new rows; unresolvable refs are dropped and
    reported, never kept as foreign ids.
    """
    version = manifest.get("agentos_version", "1.0")
    if version != IAC_VERSION:
        return {"success": False, "error": f"Unsupported IaC version: {version}"}

    resources = manifest.get("resources", {}) or {}
    total_items = sum(
        len(value) for value in resources.values() if isinstance(value, list)
    )
    if total_items > MAX_MANIFEST_ITEMS:
        return {
            "success": False,
            "error": f"Manifest too large: {total_items} items, "
                     f"max {MAX_MANIFEST_ITEMS}",
        }

    report = analyze_import(db, workspace_id, resources)
    existing_tools = _existing_tools(db, workspace_id)

    if dry_run:
        return {
            "success": True,
            "dry_run": True,
            "would_import": {
                "agents": len(resources.get("agents", [])),
                "workflows": len(resources.get("workflows", [])),
                "prompts": len(resources.get("prompts", [])),
                # Public tools already exist here, importing creates
                # nothing for them.
                "tools": len([
                    t for t in resources.get("tools", []) if not t.get("is_public")
                ]),
            },
            **report,
        }

    # Strip again on the way in: a manifest is untrusted input and
    # must not plant a secret into a tool config or prompt.
    clean_stripped: list[dict] = []
    resources = strip_secrets(copy.deepcopy(resources), "resources", clean_stripped)

    imported = {"agents": 0, "workflows": 0, "prompts": 0, "tools": 0}
    errors: list[str] = []

    tool_id_map: dict[str, str] = {}
    for tool_data in resources.get("tools", []):
        slug = str(tool_data.get("slug") or "")
        if tool_data.get("is_public"):
            existing = existing_tools.get(slug)
            if existing:
                tool_id_map[slug] = str(existing["id"])
            continue
        try:
            tool = stamp({
                "workspace_id": workspace_id,
                "name": tool_data.get("name"),
                "slug": tool_data.get("slug"),
                "description": tool_data.get("description"),
                "tool_type": tool_data.get("tool_type", "custom"),
                "source": tool_data.get("source"),
                "schema_definition": tool_data.get("schema_definition"),
                "parameters": tool_data.get("parameters"),
                "retry_config": tool_data.get("retry_config"),
                "config": tool_data.get("config"),
                "auth_type": tool_data.get("auth_type") or "none",
                "auth_config": None,
                "is_public": False,
                "is_active": True,
                "version": 1,
                "tags": None,
            })
            db.add(TOOLS, tool)
            tool_id_map[slug] = str(tool["id"])
            imported["tools"] += 1
        except Exception as e:
            errors.append(f"Tool '{tool_data.get('name')}': {str(e)}")
    for slug, tool in existing_tools.items():
        tool_id_map.setdefault(slug, str(tool["id"]))

    prompt_id_map: dict[str, str] = {
        slug: str(p["id"]) for slug, p in _existing_prompts(db, workspace_id).items()
    }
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
            if prompt_data.get("slug"):
                prompt_id_map[str(prompt_data["slug"])] = str(prompt["id"])
            imported["prompts"] += 1
        except Exception as e:
            errors.append(f"Prompt '{prompt_data.get('name')}': {str(e)}")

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
                # Draft until the owner reviews refs and turns it
                # on. An import must not start firing schedules.
                "status": "draft",
                "version": 1,
            })
            db.add(WORKFLOWS, workflow)
            imported["workflows"] += 1
        except Exception as e:
            errors.append(f"Workflow '{wf_data.get('name')}': {str(e)}")

    for agent_data in resources.get("agents", []):
        try:
            resolved_tools = [
                tool_id_map[str(ref)]
                for ref in agent_data.get("tool_refs", []) or []
                if str(ref) in tool_id_map
            ]
            prompt_ref = agent_data.get("prompt_ref") or agent_data.get("prompt_id")
            agent = stamp({
                "workspace_id": workspace_id,
                "name": agent_data.get("name"),
                "description": agent_data.get("description"),
                "system_prompt": agent_data.get("system_prompt"),
                "prompt_id": prompt_id_map.get(str(prompt_ref)) if prompt_ref else None,
                "prompt_version": agent_data.get("prompt_version"),
                "model_provider": agent_data.get("model_provider") or "openai",
                "model_name": agent_data.get("model_name") or deployment.resolve_default_model(db),
                "temperature": agent_data.get("temperature", 0.7),
                "max_tokens": agent_data.get("max_tokens", 4096),
                "config": agent_data.get("config"),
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
        **report,
    }
