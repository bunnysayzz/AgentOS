"""Agent service - CRUD, execution lifecycle, state machine (Firestore-backed)."""

import asyncio
import copy
import json
import uuid
from datetime import datetime, timezone

from app.core import deployment
from app.core.collections import AGENTS, AGENT_TEAMS, GALLERY_SNAPSHOTS, ORCHESTRATORS, WORKFLOWS, WORKSPACES
from app.core.db import AnyDB, now_iso, stamp
from app.core.enums import AgentStatus, ExecutionStatus
from app.schemas.agent import AgentCreate, AgentExecutionCreate, AgentUpdate
from app.services import auth_service, run_store, workspace_service

# Fields frozen into a gallery snapshot at publish time: everything the
# gallery serves and a clone copies. Anything not listed here (status,
# version, deleted_at, the published flag itself) stays live-only: the
# gallery shows the live status, and inclusion is governed by the live
# row's published flag plus the snapshot, never by the live fields.
SNAPSHOT_FIELDS = (
    "name",
    "description",
    "system_prompt",
    "prompt_id",
    "prompt_version",
    "prompt_label",
    "model_provider",
    "model_name",
    "temperature",
    "max_tokens",
    "config",
    "tool_ids",
)

# T7: there is no agent_executions collection any more. The run row in
# agent_runs is the only run record, and the legacy execution shape is
# a projection of it (run_store.project_execution). The execution id
# is the run id: create_execution creates the run row and points its
# execution_id at itself, so every join that used the execution id
# (ledger, telemetry, graph nodes, trace) lands on the same row.


def _invalidate_counts() -> None:
    """Dashboard counts changed: drop the read cache so the next
    load is accurate, not a TTL-old copy."""
    try:
        from app.services import read_cache

        read_cache.clear_read_cache()
    except Exception:
        pass


# ─── Errors ──────────────────────────────────────────


class AgentError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        self.message = message
        self.status_code = status_code
        super().__init__(self.message)


class AgentNotFoundError(AgentError):
    def __init__(self):
        super().__init__("Agent not found", status_code=404)


class InvalidTransitionError(AgentError):
    def __init__(self, current: ExecutionStatus, target: ExecutionStatus):
        super().__init__(
            f"Cannot transition from {current.value} to {target.value}",
            status_code=400,
        )


# ─── State Machine ──────────────────────────────────

EXECUTION_TRANSITIONS: dict[ExecutionStatus, set[ExecutionStatus]] = {
    ExecutionStatus.PENDING: {ExecutionStatus.RUNNING, ExecutionStatus.CANCELLED},
    ExecutionStatus.RUNNING: {ExecutionStatus.COMPLETED, ExecutionStatus.FAILED, ExecutionStatus.PAUSED, ExecutionStatus.CANCELLED},
    ExecutionStatus.PAUSED: {ExecutionStatus.RUNNING, ExecutionStatus.CANCELLED},
    ExecutionStatus.COMPLETED: set(),
    ExecutionStatus.FAILED: set(),
    ExecutionStatus.CANCELLED: set(),
}


def validate_transition(current: ExecutionStatus, target: ExecutionStatus) -> None:
    """Validate an execution status transition."""
    if target not in EXECUTION_TRANSITIONS.get(current, set()):
        raise InvalidTransitionError(current, target)


def _duration_ms(started_iso: str | None) -> int | None:
    if not started_iso:
        return None
    try:
        start = datetime.fromisoformat(started_iso.replace("Z", "+00:00"))
        return int((datetime.now(timezone.utc) - start).total_seconds() * 1000)
    except Exception:
        return None


# ─── Agent CRUD ─────────────────────────────────────


def _validate_model_provider(provider: str) -> None:
    """Reject a model_provider that is not a known LLMProvider (400).

    The old free string let an agent be created with a provider that
    no gateway code knows, and the run failed later with a confusing
    routing error instead of a clear refusal at create time.
    """
    from app.core.enums import LLMProvider

    try:
        LLMProvider(str(provider or "").strip().lower())
    except ValueError:
        raise AgentError(f"Unknown model provider '{provider}'", status_code=400)


async def agent_provider_warnings(
    db: AnyDB, provider_slug: str, workspace_id: str
) -> list[str]:
    """Warnings for an agent's provider: a known provider with no
    configured key yet. The agent is still created (keys can be added
    after), but the caller sees the warning on the response instead of
    finding out at run time.
    """
    from app.core.enums import LLMProvider
    from app.services import provider_service

    try:
        LLMProvider(str(provider_slug or "").strip().lower())
    except ValueError:
        return [f"Unknown model provider '{provider_slug}'"]
    configured: set[str] = set()
    for cfg in await provider_service.list_provider_configs(db):
        if cfg.get("is_active"):
            configured.add(str(cfg.get("provider") or ""))
    for cfg in await provider_service.list_workspace_provider_configs(
        db, str(workspace_id)
    ):
        configured.add(str(cfg.get("provider") or ""))
    if str(provider_slug) not in configured:
        return [
            f"Provider '{provider_slug}' has no API key configured yet. "
            "Add one on the Providers page or the agent will fail at run time."
        ]
    return []


async def _validate_prompt_binding(
    db: AnyDB, workspace_id: str, prompt_id: str | None,
    prompt_version: int | None, prompt_label: str | None = None,
) -> None:
    """Check a prompt binding points at a real prompt + version.

    Prompts are workspace-scoped, so the prompt must live in this
    workspace. A missing prompt or a missing pinned version is a 400
    at write time, not a failed run later.
    """
    if not prompt_id:
        return
    from app.services import prompt_service

    prompt = await prompt_service.get_prompt_by_id(db, str(prompt_id))
    if prompt is None or not (
        str(prompt.get("workspace_id") or "") == str(workspace_id)
        or prompt.get("is_public")
    ):
        raise AgentError(
            f"prompt '{prompt_id}' does not exist in this workspace",
            status_code=400,
        )
    if prompt_version is not None:
        version = await prompt_service.get_version(db, str(prompt_id), int(prompt_version))
        if version is None:
            raise AgentError(
                f"prompt '{prompt_id}' has no version {prompt_version}",
                status_code=400,
            )
    if prompt_label is not None:
        if prompt_label not in prompt_service.PROMPT_LABELS:
            raise AgentError(
                f"prompt_label must be one of {', '.join(prompt_service.PROMPT_LABELS)}",
                status_code=400,
            )
        if prompt_label not in prompt_service.prompt_labels(prompt):
            raise AgentError(
                f"prompt '{prompt_id}' has no {prompt_label} version yet. "
                f"Promote a version to {prompt_label} first.",
                status_code=400,
            )


async def _validate_tool_secret_refs(
    db: AnyDB, workspace_id: str, tool_ids: list | None
) -> None:
    """Bind-time checks: tool ids must resolve in this workspace.

    A stale, duplicate or cross-workspace tool id is a 400 at bind
    time, not a failed run later. Public tools resolve like the
    registry resolves them. A bound tool's {{secrets.NAME}} refs must
    also name live secrets in this workspace. A secret deleted after
    the bind still fails gracefully at run time, as before.
    """
    if not tool_ids:
        return
    from app.services import secret_service, tool_registry, tool_service

    refs = [str(t or "") for t in tool_ids]
    if len(set(refs)) != len(refs):
        raise AgentError("tool_ids contains duplicates", status_code=400)
    registry_tools, _unavailable = await tool_registry.list_registry_tools(
        db, str(workspace_id)
    )
    mcp_tools = [t for t in registry_tools if str(t.get("id") or "").startswith("mcp:")]
    seen: list[str] = []
    for tool_id in tool_ids:
        ref = str(tool_id or "")
        if not ref:
            raise AgentError("tool_ids contains an empty id", status_code=400)
        tool = await tool_registry.resolve_tool(
            db, str(workspace_id), ref, mcp_tools=mcp_tools
        )
        if tool is None and ref.startswith("mcp:"):
            # A bound MCP tool on a dead or disabled server stays
            # bound and fails fast at run time. Only an unknown or
            # cross-workspace server is a bind-time error.
            from app.core.collections import CUSTOM_MCP_SERVERS

            server_id = ref.split(":", 2)[1] if ref.count(":") >= 2 else ""
            server = db.get(CUSTOM_MCP_SERVERS, server_id) if server_id else None
            if server is not None and not server.get("deleted_at") and (
                not server.get("workspace_id")
                or str(server.get("workspace_id")) == str(workspace_id)
            ):
                continue
        if tool is None:
            raise AgentError(
                f"tool '{ref}' does not exist in this workspace "
                "(deleted, disabled, or from another workspace)",
                status_code=400,
            )
        if ref.startswith("mcp:"):
            continue
        for slug in tool_service.collect_secret_refs(
            tool.get("parameters")
        ) + tool_service.collect_secret_refs(tool.get("auth_config")):
            if slug not in seen:
                seen.append(slug)
    for slug in seen:
        if not await secret_service.secret_exists(db, str(workspace_id), slug):
            raise AgentError(
                f"Secret '{slug}' not found in this workspace. Add it on the "
                "Secrets page, or remove the reference.",
                status_code=400,
            )


def _reject_secret_refs_in_prompt(text) -> None:
    """Secret refs in instructions would be resolved into the model
    context and the run checkpoint. Secrets belong in tool config,
    where they are resolved server-side at call time only."""
    from app.services import secret_service

    refs = secret_service.find_secret_refs(text or "")
    if refs:
        raise AgentError(
            "Secret references cannot go in agent instructions: they "
            "would be sent to the model. Put the secret on a tool "
            "instead, where it stays server-side.",
            status_code=400,
        )


def _validate_guardrail_config(config) -> None:
    """Reject a broken output schema at save time, not at run time."""
    raw = (config or {}).get("guardrails") if isinstance(config, dict) else None
    if not isinstance(raw, dict):
        return
    schema = raw.get("output_schema")
    if schema is None:
        return
    from app.services import guardrails

    problems = guardrails.validate_output_schema_definition(schema)
    if problems:
        raise AgentError(
            "Invalid output schema: " + "; ".join(problems), status_code=400
        )
    retries = raw.get("output_max_retries")
    if retries is not None and (
        not isinstance(retries, int) or isinstance(retries, bool)
        or retries < 0 or retries > 5
    ):
        raise AgentError(
            "output_max_retries must be an integer between 0 and 5",
            status_code=400,
        )


async def create_agent(db: AnyDB, workspace_id: str, agent_in: AgentCreate) -> dict:
    """Create a new agent within a workspace."""
    from app.services import hosted_service

    hosted_service.check_creation_cap(db, str(workspace_id), "agents")
    _reject_secret_refs_in_prompt(agent_in.system_prompt)
    _validate_guardrail_config(agent_in.config)
    _validate_model_provider(agent_in.model_provider)
    await _validate_prompt_binding(
        db, str(workspace_id), agent_in.prompt_id, agent_in.prompt_version,
        agent_in.prompt_label,
    )
    await _validate_tool_secret_refs(db, str(workspace_id), agent_in.tool_ids)
    agent = stamp({
        "workspace_id": str(workspace_id),
        "name": agent_in.name,
        "description": agent_in.description,
        "system_prompt": agent_in.system_prompt,
        "prompt_id": agent_in.prompt_id,
        "prompt_version": agent_in.prompt_version,
        "prompt_label": agent_in.prompt_label,
        "model_provider": agent_in.model_provider,
        "model_name": agent_in.model_name,
        "temperature": agent_in.temperature,
        "max_tokens": agent_in.max_tokens,
        "config": agent_in.config,
        "tool_ids": agent_in.tool_ids,
        "save_output_as_artifact": agent_in.save_output_as_artifact,
        "status": AgentStatus.DRAFT.value,
        "version": 1,
        # Gallery fields - nothing starts published.
        "published": False,
        "published_at": None,
        "cloned_from": None,
    })
    db.add(AGENTS, agent)
    _invalidate_counts()
    return agent


def agent_status_error(agent: dict) -> str | None:
    """Why this agent cannot run, or None when it can.

    One gate for every execute path (direct, team, orchestrator,
    workflow, schedule, API): only an active agent runs. A row with
    no status at all is a synthetic/internal agent and passes.
    """
    raw_status = agent.get("status")
    status = str(getattr(raw_status, "value", raw_status) or "").strip().lower()
    # Rows written before status was normalized can carry the enum
    # repr ("agentstatus.active") after a store round trip. Read
    # the value part so those agents are not locked out of running.
    if status.startswith("agentstatus."):
        status = status.removeprefix("agentstatus.")
    if status and status != AgentStatus.ACTIVE.value:
        return (
            f"Agent '{agent.get('name') or agent.get('id')}' is "
            f"'{status}'. Set it to 'active' before running it."
        )
    return None


async def get_agent_by_id(db: AnyDB, agent_id: str) -> dict | None:
    """Get an agent by ID."""
    agent = db.get(AGENTS, str(agent_id))
    if agent is None or agent.get("deleted_at"):
        return None
    return agent


async def list_workspace_agents(
    db: AnyDB, workspace_id: str, page: int = 1, page_size: int = 50
) -> tuple[list[dict], int]:
    """List all agents in a workspace with pagination."""
    rows = [r for r in db.query(AGENTS, "workspace_id", str(workspace_id)) if not r.get("deleted_at")]
    rows.sort(key=lambda r: (r.get("updated_at") or "", r.get("created_at") or ""), reverse=True)
    total = len(rows)
    start = (page - 1) * page_size
    return rows[start : start + page_size], total


async def update_agent(db: AnyDB, agent: dict, agent_in: AgentUpdate) -> dict:
    """Update an agent."""
    update_data = agent_in.model_dump(exclude_unset=True)
    if update_data.get("status") is not None:
        # Store the plain value, never the enum: a store round trip
        # turns the enum into its repr and the run gate then reads
        # "agentstatus.active" and refuses an active agent.
        update_data["status"] = AgentStatus(update_data["status"]).value
    if "system_prompt" in update_data:
        _reject_secret_refs_in_prompt(update_data.get("system_prompt"))
    if "config" in update_data:
        _validate_guardrail_config(update_data.get("config"))
    if "model_provider" in update_data and update_data.get("model_provider"):
        _validate_model_provider(update_data["model_provider"])
    if (
        "prompt_id" in update_data or "prompt_version" in update_data
        or "prompt_label" in update_data
    ):
        # Validate the binding as a whole: the prompt id may come
        # from this update or from the stored agent, same for the
        # pinned version. Clearing the prompt id clears the pin too.
        prompt_id = update_data.get("prompt_id", agent.get("prompt_id"))
        prompt_version = update_data.get("prompt_version", agent.get("prompt_version"))
        prompt_label = update_data.get("prompt_label", agent.get("prompt_label"))
        if prompt_id is None:
            prompt_version = None
            prompt_label = None
            update_data["prompt_version"] = None
            update_data["prompt_label"] = None
        await _validate_prompt_binding(
            db, str(agent.get("workspace_id") or ""), prompt_id,
            prompt_version, prompt_label,
        )
    if "tool_ids" in update_data:
        # The new list replaces the old one, so the new bindings are
        # what get checked, not the union.
        await _validate_tool_secret_refs(
            db, str(agent.get("workspace_id") or ""), update_data.get("tool_ids")
        )
        # Removing the last MCP tool is an explicit off: without the
        # flag the runtime sweep would add every enabled MCP server
        # back on the next run. Adding one back clears it.
        old_mcp = [t for t in agent.get("tool_ids") or [] if str(t).startswith("mcp:")]
        new_mcp = [t for t in update_data.get("tool_ids") or [] if str(t).startswith("mcp:")]
        cfg = dict(update_data.get("config") or agent.get("config") or {})
        if old_mcp and not new_mcp:
            cfg["mcp_tools_enabled"] = False
            update_data["config"] = cfg
        elif new_mcp and cfg.get("mcp_tools_enabled") is False:
            cfg.pop("mcp_tools_enabled", None)
            update_data["config"] = cfg

    config_fields = {"system_prompt", "prompt_id", "prompt_version", "prompt_label", "model_provider", "model_name", "temperature", "max_tokens", "config", "tool_ids", "save_output_as_artifact"}
    changed = [
        f for f in sorted(config_fields & set(update_data.keys()))
        if update_data.get(f) != agent.get(f)
    ]
    if changed:
        # Behaviour history: freeze the previous comparable config
        # before overwriting, so compare can diff version against
        # version, not only agent against agent. Capped, scrubbed of
        # secret-looking config values, newest last.
        from app.services.skill_service import scrub_config

        history = list(agent.get("config_history") or [])
        history.append({
            "version": agent.get("version") or 1,
            "changed_fields": changed,
            "recorded_at": now_iso(),
            "snapshot": {
                "name": agent.get("name"),
                "system_prompt": agent.get("system_prompt"),
                "model_provider": agent.get("model_provider"),
                "model_name": agent.get("model_name"),
                "temperature": agent.get("temperature"),
                "max_tokens": agent.get("max_tokens"),
                "tool_ids": list(agent.get("tool_ids") or []),
                "config": scrub_config(copy.deepcopy(agent.get("config") or {})),
            },
        })
        agent["config_history"] = history[-20:]
        agent["version"] = (agent.get("version") or 1) + 1

    for field, value in update_data.items():
        if value is not None or field == "config" or field == "tool_ids":
            agent[field] = value
        else:
            agent[field] = value

    db.set(AGENTS, agent["id"], agent)
    return agent


async def delete_agent(db: AnyDB, agent: dict) -> list[dict]:
    """Soft-delete an agent.

    Returns the workflows left with nodes bound to it, so the caller
    can warn about them: [{id, name, nodes: [node names]}]. The nodes
    themselves are marked, not removed: deleting them silently would
    rewrite the workflow behind the user's back, while a marked node
    shows up visibly orphaned on the canvas until it is rebound or
    deleted there.
    """
    agent["deleted_at"] = now_iso()
    agent["status"] = AgentStatus.ARCHIVED.value
    agent["published"] = False
    agent["published_at"] = None
    db.set(AGENTS, agent["id"], agent)
    # A deleted agent leaves the gallery too: drop its snapshots so no
    # frozen copy keeps serving after the live row is gone.
    _delete_snapshots(db, agent["id"])
    # Its memory stays: sessions are workspace data, not agent data,
    # so deleting the agent must not wipe the sessions it wrote to.
    # The rows never surface by agent id again: list_agent_memory
    # returns nothing for a deleted agent, and the session list shows
    # the agent as "Unknown agent" once the name is gone.
    # And it leaves every team member list in the workspace, so the
    # next run does not fail on a ghost member. Orchestrator lists
    # keep it instead, flagged deleted: the card keeps showing who
    # it was, and a run still fails fast on the ghost.
    _invalidate_counts()
    _prune_deleted_member(db, agent)
    # Workflow nodes are the one place it is NOT pruned: an agent node
    # only holds the id in its config, so without this the workflow
    # keeps pointing at a deleted agent and fails at run time with
    # nothing on the canvas saying why.
    return _mark_deleted_agent_workflow_nodes(db, agent)


def _mark_deleted_agent_workflow_nodes(db: AnyDB, agent: dict) -> list[dict]:
    """Flag workflow nodes bound to a deleted agent.

    Walks every live workflow in the workspace, including loop and
    iteration bodies, and sets ``config.agent_deleted`` on agent and
    agent_call nodes whose ``config.agent_id`` is the deleted agent.
    The agent id stays in the config so the node still says which
    agent it lost, and a later save that rebinds the node to a live
    agent clears the flag (see workflow_service.update_workflow).
    """
    agent_id = str(agent["id"])
    workspace_id = str(agent.get("workspace_id") or "")
    affected: list[dict] = []
    for row in db.query(WORKFLOWS, "workspace_id", workspace_id):
        if row.get("deleted_at"):
            continue
        dag = row.get("dag_definition") or {}
        orphaned: list[str] = []

        def walk(nodes: list) -> None:
            for node in nodes or []:
                if not isinstance(node, dict):
                    continue
                ntype = str(node.get("type") or "").lower()
                config = node.get("config") or {}
                if ntype in ("agent", "agent_call"):
                    if str(config.get("agent_id") or "") == agent_id:
                        config["agent_deleted"] = True
                        node["config"] = config
                        orphaned.append(str(node.get("name") or node.get("id") or "agent node"))
                elif ntype in ("loop", "iteration"):
                    walk(config.get("nodes") or [])

        walk(dag.get("nodes") or [])
        if orphaned:
            row["dag_definition"] = dag
            db.set(WORKFLOWS, row["id"], row)
            affected.append({"id": str(row["id"]), "name": str(row.get("name") or row["id"]), "nodes": orphaned})
    return affected


def _prune_deleted_member(db: AnyDB, agent: dict) -> None:
    """Flag a deleted agent in orchestrator lists, drop it from teams.

    Orchestrators keep the deleted member in the stored list, flagged
    ``deleted``, with its stored name and order untouched: the card
    keeps showing who it was, and refresh_members() re-flags it on
    read. Dropping it here emptied the card at delete time, before
    the read refresh ever got a row to flag. Same for the supervisor
    slot: the id and name stay, flagged ``supervisor_deleted``.
    Teams are different on purpose: their read refresh drops deleted
    members and clears the slot, so the prune still drops them there.
    Either way a run fails fast on the ghost instead of silently
    running the survivors.
    """
    agent_id = str(agent["id"])
    workspace_id = str(agent.get("workspace_id") or "")
    for row in db.query(ORCHESTRATORS, "workspace_id", workspace_id):
        if row.get("deleted_at"):
            continue
        changed = False
        for member in row.get("members") or []:
            is_deleted_member = str(member.get("agent_id") or "") == agent_id
            if is_deleted_member and not member.get("deleted"):
                member["deleted"] = True
                changed = True
        is_deleted_supervisor = str(row.get("supervisor_agent_id") or "") == agent_id
        if is_deleted_supervisor and not row.get("supervisor_deleted"):
            row["supervisor_deleted"] = True
            changed = True
        if changed:
            db.set(ORCHESTRATORS, row["id"], row)
    for row in db.query(AGENT_TEAMS, "workspace_id", workspace_id):
        if row.get("deleted_at"):
            continue
        members = [
            m for m in (row.get("members") or [])
            if str(m.get("agent_id") or "") != agent_id
        ]
        changed = len(members) != len(row.get("members") or [])
        if str(row.get("supervisor_agent_id") or "") == agent_id:
            row["supervisor_agent_id"] = None
            row["supervisor_agent_name"] = None
            changed = True
        if not changed:
            continue
        for index, member in enumerate(members):
            member["order"] = index
        row["members"] = members
        db.set(AGENT_TEAMS, row["id"], row)


# ─── Gallery (publish / unpublish / clone) ─────────────


def get_latest_snapshot(db: AnyDB, agent_id: str) -> dict | None:
    """The newest gallery snapshot for an agent, or None."""
    rows = db.query(GALLERY_SNAPSHOTS, "agent_id", str(agent_id))
    if not rows:
        return None
    return max(rows, key=lambda r: (r.get("snapshot_version") or 0, r.get("created_at") or ""))


def _delete_snapshots(db: AnyDB, agent_id: str) -> None:
    for snap in db.query(GALLERY_SNAPSHOTS, "agent_id", str(agent_id)):
        db.delete(GALLERY_SNAPSHOTS, str(snap["id"]))


def _write_snapshot(
    db: AnyDB, agent: dict, version: int, published_at: str
) -> dict:
    """Freeze the live agent's publishable fields as a snapshot row.

    Deep-copied: the in-memory store hands out the same dict objects,
    so a shallow copy would let a later live edit mutate the frozen
    row through the shared config / tool_ids references.
    """
    snap = stamp({
        "agent_id": str(agent["id"]),
        "snapshot_version": version,
        "published_at": published_at,
        "workspace_id": agent.get("workspace_id"),
        **{f: copy.deepcopy(agent.get(f)) for f in SNAPSHOT_FIELDS},
    })
    db.add(GALLERY_SNAPSHOTS, snap)
    return snap


def _backfill_snapshot(db: AnyDB, agent: dict) -> dict:
    """Lazy migration for agents published before snapshots existed.

    The gallery never serves a live row, not even a legacy publish:
    the first gallery read after the deploy freezes the live row as
    version 1, and every later read serves that frozen copy.
    """
    return _write_snapshot(
        db, agent, 1, agent.get("published_at") or now_iso()
    )


def _snapshot_view(db: AnyDB, agent: dict, snap: dict) -> dict:
    """An agent-shaped dict built from the frozen snapshot.

    The id stays the live agent's id (gallery URLs and clone-by-id
    both key on it); every publishable field comes from the snapshot,
    deep-copied again so a caller mutating the view (the runtime caps
    max_tokens on the dict it runs) can never touch the stored row.
    Status is the one live field: pausing a published agent still
    shows as paused in the gallery, exactly as before.
    """
    view = {
        "id": agent["id"],
        "workspace_id": snap.get("workspace_id") or agent.get("workspace_id"),
        "status": agent.get("status"),
        "version": agent.get("version"),
        "published": True,
        "published_at": snap.get("published_at"),
        "created_at": snap.get("created_at"),
        "updated_at": snap.get("updated_at"),
        "cloned_from": agent.get("cloned_from"),
    }
    for field in SNAPSHOT_FIELDS:
        view[field] = copy.deepcopy(snap.get(field))
    return view


def _published_view(db: AnyDB, agent: dict) -> dict | None:
    """The enriched gallery view of a live agent row, or None.

    Returns None when the agent is not published or is deleted. The
    frozen copy is what the gallery serves; the live row only gates
    inclusion.
    """
    if agent is None or agent.get("deleted_at") or not agent.get("published"):
        return None
    snap = get_latest_snapshot(db, agent["id"]) or _backfill_snapshot(db, agent)
    return _enrich_gallery_agent(db, _snapshot_view(db, agent, snap))


async def set_published(db: AnyDB, agent: dict, published: bool) -> dict:
    """Publish or unpublish an agent in the public community gallery.

    Only ACTIVE agents can be published - a draft/paused agent has no place
    in a public gallery.

    Publishing freezes the agent's publishable fields into a new
    gallery_snapshots row (versioned, so republishing writes a new
    version and the gallery moves to it). Editing the live agent
    afterwards touches the live row only; the snapshot, and what the
    gallery serves, does not move until the next publish. Unpublishing
    drops the snapshots, so the gallery stops serving the agent at once.
    """
    if published and agent.get("status") != AgentStatus.ACTIVE.value:
        raise AgentError(
            "Only active agents can be published. Activate the agent first.",
            status_code=400,
        )
    agent["published"] = published
    agent["published_at"] = now_iso() if published else None
    db.set(AGENTS, agent["id"], agent)
    if published:
        latest = get_latest_snapshot(db, agent["id"])
        version = ((latest or {}).get("snapshot_version") or 0) + 1
        _write_snapshot(db, agent, version, agent["published_at"])
    else:
        _delete_snapshots(db, agent["id"])
    return agent


def _is_demo_agent(db: AnyDB, agent: dict) -> bool:
    """True when the agent lives in the public demo workspace."""
    workspace_id = agent.get("workspace_id")
    if not workspace_id:
        return False
    ws = db.get(WORKSPACES, str(workspace_id))
    # demo_seed marks a signed-in user's seeded copy (#494): its
    # flagship agents were published by the seed, so five copies
    # showed the same three templates five times in the gallery.
    return bool(ws and (ws.get("is_demo") or ws.get("demo_seed")))


def _enrich_gallery_agent(db: AnyDB, agent: dict) -> dict:
    """Attach public metadata (author username, workspace name) to an agent."""
    ws = None
    if agent.get("workspace_id"):
        ws = db.get(workspace_service.WORKSPACES, str(agent["workspace_id"]))
    owner = None
    if ws and ws.get("owner_id"):
        owner = auth_service.get_user_by_id(db, ws["owner_id"]) or {}
    enriched = dict(agent)
    if ws and ws.get("is_demo"):
        # The demo workspace owner is synthetic (demo-owner, no user
        # row), so the lookup below falls back to "anonymous" for every
        # demo agent. Demo agents are AgentOS's own.
        enriched["author_username"] = "AgentOS"
    else:
        enriched["author_username"] = (owner or {}).get("username") or "anonymous"
    enriched["workspace_name"] = (ws or {}).get("name") or "Unknown workspace"
    enriched["tool_count"] = len(agent.get("tool_ids") or [])
    return enriched


async def list_published_agents(
    db: AnyDB, page: int = 1, page_size: int = 24, include_demo: bool = True
) -> tuple[list[dict], int]:
    """List all published agents (newest first) with author info.

    The single equality filter (published == True) is pushed to Firestore;
    soft-deletes are filtered out in Python. What each row serves is the
    frozen snapshot, never the live row: editing a published agent does
    not move what the gallery shows until the next publish.

    ``include_demo`` is False for signed-in callers: the demo workspace
    must never be shown to a logged-in user on any page, and the gallery
    is no exception. Guests still see the demo agents.
    """
    rows = [r for r in db.query(AGENTS, "published", True) if not r.get("deleted_at")]
    if not include_demo:
        rows = [r for r in rows if not _is_demo_agent(db, r)]
    views = []
    for r in rows:
        view = _published_view(db, r)
        if view is not None:
            views.append(view)
    views.sort(key=lambda r: r.get("published_at") or "", reverse=True)
    # Identical templates published from several seeded copies are
    # one gallery entry, newest wins (#494). Distinct agents that
    # merely share a name but differ in prompt stay listed.
    seen_templates: set[tuple] = set()
    deduped = []
    for view in views:
        key = (
            str(view.get("name") or "").strip().lower(),
            str(view.get("system_prompt") or ""),
            str(view.get("model_provider") or ""),
            str(view.get("model_name") or ""),
        )
        if key in seen_templates:
            continue
        seen_templates.add(key)
        deduped.append(view)
    views = deduped
    total = len(views)
    start = (page - 1) * page_size
    return views[start : start + page_size], total


async def get_published_agent_by_id(
    db: AnyDB, agent_id: str, include_demo: bool = True
) -> dict | None:
    """Get a single published agent (public gallery view).

    Returns the frozen snapshot, not the live row: the demo guest chat
    and the clone path both read through here, so both run / copy the
    published version, not whatever the live agent has become since.
    Signed-in callers pass include_demo=False: demo agents are
    guest-only, by id exactly as in the list.
    """
    agent = await get_agent_by_id(db, agent_id)
    if agent is None:
        return None
    if not include_demo and _is_demo_agent(db, agent):
        return None
    return _published_view(db, agent)


async def clone_agent(db: AnyDB, source: dict, target_workspace_id: str) -> dict:
    """Clone a published agent into another workspace.

    Safety: secrets are workspace-scoped and encrypted, and tool bindings are
    workspace-scoped - neither is copied. The clone starts as a DRAFT so the
    user reviews and activates it before it can run.
    """
    config = dict(source.get("config") or {})
    config.pop("injected_secrets", None)

    # Tool bindings: copy the ids that exist in the target workspace
    # (the same slug in the target workspace counts as the same tool);
    # anything else is dropped with a warning on the clone, never
    # silently. Secret refs in the prompt are checked against the
    # target workspace the same way; the clone stays a DRAFT so the
    # user reviews it before it can run.
    from app.services import custom_mcp_service, secret_service, tool_service

    clone_warnings: list[str] = []
    copied_tool_ids: list[str] = []
    target_tools, _total = await tool_service.list_workspace_tools(
        db, str(target_workspace_id)
    )
    target_mcp_ids: set[str] | None = None
    for tool_id in source.get("tool_ids") or []:
        # MCP tools are synthetic rows (``mcp:{server}:{name}``), not
        # registered tools: get_tool_by_id returns None for them, so
        # they used to be dropped with "no longer exists". Keep the
        # binding when the target workspace has the same server
        # enabled (same-workspace clones and instance-level servers),
        # warn and drop it otherwise. The check reads the stored tool
        # snapshot only, it never calls the server.
        if str(tool_id).startswith("mcp:"):
            if target_mcp_ids is None:
                target_mcp_ids = set()
                for server in await custom_mcp_service.list_custom_mcp_servers(
                    db, str(target_workspace_id), include_instance=True
                ):
                    for snap in server.get("tools") or []:
                        if snap.get("name"):
                            target_mcp_ids.add(
                                f"mcp:{server['id']}:{snap['name']}"
                            )
            if str(tool_id) in target_mcp_ids:
                copied_tool_ids.append(str(tool_id))
            else:
                clone_warnings.append(
                    f"tool '{tool_id}' was not copied: its MCP server "
                    "is not enabled in the target workspace"
                )
            continue
        tool = await tool_service.get_tool_by_id(db, str(tool_id))
        if tool is None:
            clone_warnings.append(
                f"tool '{tool_id}' was not copied: it no longer exists"
            )
            continue
        if str(tool.get("workspace_id") or "") == str(target_workspace_id) or tool.get("is_public"):
            copied_tool_ids.append(str(tool["id"]))
            continue
        params = tool.get("parameters") or {}
        match = None
        if params.get("connector_id") and params.get("connector_action"):
            # Connector tool slugs embed the source connection id, so
            # slug match never works across workspaces. Match the
            # target workspace's own connection for the same action;
            # credentials themselves never copy.
            candidates = [
                t for t in target_tools
                if (t.get("parameters") or {}).get("connector_id") == params.get("connector_id")
                and (t.get("parameters") or {}).get("connector_action") == params.get("connector_action")
            ]
            candidates.sort(key=lambda t: str(t.get("id")))
            match = candidates[0] if candidates else None
            if len(candidates) > 1:
                clone_warnings.append(
                    f"tool '{tool.get('name')}' matched multiple "
                    f"{params.get('connector_id')} connections in the target "
                    "workspace; the first was used, check the binding"
                )
            if match is None:
                clone_warnings.append(
                    f"tool '{tool.get('name')}' was not copied: connect "
                    f"{params.get('connector_id')} in this workspace first, "
                    "then re-clone or bind the tool"
                )
                continue
        if match is None:
            match = next(
                (t for t in target_tools if (t.get("slug") or "") == (tool.get("slug") or "")),
                None,
            )
        if match is not None:
            copied_tool_ids.append(str(match["id"]))
        else:
            clone_warnings.append(
                f"tool '{tool.get('name')}' was not copied: no matching "
                "tool in the target workspace"
            )
    for secret_name in secret_service.find_secret_refs(source.get("system_prompt") or ""):
        value = await secret_service.get_secret_value_by_slug(
            db, str(target_workspace_id), secret_name
        )
        if value is None:
            clone_warnings.append(
                f"secret '{secret_name}' referenced in the system prompt "
                "does not exist in the target workspace"
            )

    # Prompt binding: prompts are workspace-scoped, so the binding
    # only survives when the target workspace has the same prompt.
    # Otherwise it is dropped with a warning, never silently, and the
    # clone falls back to its copied system prompt text.
    from app.services import prompt_service

    prompt_id = source.get("prompt_id")
    prompt_version = source.get("prompt_version")
    if prompt_id:
        target_prompt = await prompt_service.get_prompt_by_id(db, str(prompt_id))
        if target_prompt is None or not (
            str(target_prompt.get("workspace_id") or "") == str(target_workspace_id)
            or target_prompt.get("is_public")
        ):
            clone_warnings.append(
                f"prompt binding '{prompt_id}' was not copied: "
                "that prompt does not exist in the target workspace"
            )
            prompt_id = None
            prompt_version = None
        elif prompt_version is not None:
            version = await prompt_service.get_version(db, str(prompt_id), int(prompt_version))
            if version is None:
                clone_warnings.append(
                    f"prompt binding '{prompt_id}' was not copied: "
                    f"version {prompt_version} does not exist in the target workspace"
                )
                prompt_id = None
                prompt_version = None

    # Provider credential check, same warning template creation shows.
    try:
        for warning in await agent_provider_warnings(
            db, source.get("model_provider", "openai"),
            str(target_workspace_id),
        ):
            if warning not in clone_warnings:
                clone_warnings.append(warning)
    except Exception:
        pass
    source_desc = (source.get("description") or "").strip()
    description = source_desc + (
        "\n\nCloned from the AgentOS community gallery." if source_desc
        else "Cloned from the AgentOS community gallery."
    )

    agent = stamp({
        "workspace_id": str(target_workspace_id),
        "name": source.get("name", "Untitled agent"),
        "description": description,
        "system_prompt": source.get("system_prompt"),
        "prompt_id": prompt_id,
        "prompt_version": prompt_version,
        "model_provider": source.get("model_provider", "openai"),
        "model_name": source.get("model_name") or deployment.resolve_default_model(db),
        "temperature": source.get("temperature", 0.7),
        "max_tokens": source.get("max_tokens", 4096),
        "config": config,
        "tool_ids": copied_tool_ids,
        "status": AgentStatus.DRAFT.value,
        "version": 1,
        "published": False,
        "published_at": None,
        "cloned_from": source.get("id"),
        "clone_warnings": clone_warnings,
    })
    db.add(AGENTS, agent)
    return agent


# One lock per (workspace, source agent): the check-then-create in
# One lock per (workspace, gallery agent name): the check-then-create in
# clone_agent_idempotent must be atomic, otherwise two clone requests
# racing each other both pass the "already cloned" check and both write
# a draft. The app runs as a single uvicorn process, so a process-level
# lock is enough (same pattern as the demo seed lock).
#
# The lock is keyed by name, not source id: the hourly demo reset deletes
# the public demo workspace and re-seeds it, so the published gallery
# agent gets a brand-new id every hour. Two clones of the "same" agent
# made across a reset therefore carry different source ids; keying the
# lock (and the lookup below) by id alone lets the second one through.
_clone_locks: dict[str, asyncio.Lock] = {}


def _clone_name_key(name: str | None) -> str:
    """Normalized gallery clone name: stripped, casefolded.

    Clone names come from the source agent, so two clones of the same
    gallery agent spell the name identically; the normalization only
    guards against stray case or whitespace differences.
    """
    return str(name or "Untitled agent").strip().casefold()


def _clone_lock_key(target_workspace_id: str, source: dict) -> str:
    return f"{target_workspace_id}:{_clone_name_key(source.get('name'))}"


def _get_clone_lock(key: str) -> asyncio.Lock:
    lock = _clone_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _clone_locks[key] = lock
    return lock


def _find_clone(db: AnyDB, source: dict, target_workspace_id: str) -> dict | None:
    """Return the live clone of a gallery agent in a workspace, if any.

    Matches by ``cloned_from`` first, and by name among gallery clones
    as well: the hourly demo reset re-seeds the published agent with a
    new id, so a clone made before the reset carries a ``cloned_from``
    that will never match again. Only rows that are themselves clones
    (``cloned_from`` set) count for the name match, so a hand-made
    agent that happens to share the name is never returned as the clone.
    """
    source_id = str(source.get("id") or "")
    name_key = _clone_name_key(source.get("name"))
    for row in db.query(AGENTS, "workspace_id", str(target_workspace_id)):
        if row.get("deleted_at"):
            continue
        cloned_from = str(row.get("cloned_from") or "")
        if not cloned_from:
            continue
        if cloned_from == source_id:
            return row
        if _clone_name_key(row.get("name")) == name_key:
            return row
    return None


async def clone_agent_idempotent(
    db: AnyDB, source: dict, target_workspace_id: str
) -> tuple[dict, bool]:
    """Clone a gallery agent, returning the existing draft when one exists.

    Returns (agent, created): created is False when the workspace already
    had a live clone of this gallery agent, so cloning twice (double
    click, retry after a slow response, REST and GraphQL fired together,
    or a second clone after the hourly demo reset rotated the source
    id) stacks one draft instead of several identical ones.
    """
    key = _clone_lock_key(str(target_workspace_id), source)
    async with _get_clone_lock(key):
        existing = _find_clone(db, source, str(target_workspace_id))
        if existing is not None:
            return existing, False
        return await clone_agent(db, source, str(target_workspace_id)), True


def dedupe_cloned_agents(db: AnyDB) -> dict:
    """Soft-delete extra clones of the same gallery agent in a workspace.

    One-time repair for clones created before cloning was idempotent (or
    through the old check-then-create race): per (workspace, name) group
    among gallery clones, keep the oldest live clone and soft-delete the
    rest with the same semantics as delete_agent (deleted_at, archived,
    unpublished). Grouping by name, not ``cloned_from``: the hourly demo
    reset re-seeds the published agent with a new id, so clones made
    across resets carry different ``cloned_from`` values and grouping by
    it saw one group of one each and removed nothing. Idempotent: a
    second run finds nothing to remove.
    """
    groups: dict[tuple[str, str], list[dict]] = {}
    for row in db.query(AGENTS):
        cloned_from = str(row.get("cloned_from") or "")
        if not cloned_from or row.get("deleted_at"):
            continue
        groups.setdefault(
            (str(row.get("workspace_id") or ""), _clone_name_key(row.get("name"))),
            [],
        ).append(row)

    removed = 0
    for rows in groups.values():
        if len(rows) < 2:
            continue
        rows.sort(key=lambda r: (r.get("created_at") or "", str(r.get("id") or "")))
        for extra in rows[1:]:
            extra["deleted_at"] = now_iso()
            extra["status"] = AgentStatus.ARCHIVED.value
            extra["published"] = False
            extra["published_at"] = None
            db.set(AGENTS, str(extra["id"]), extra)
            removed += 1
    return {"groups": len(groups), "removed": removed}


# ─── Execution Lifecycle (T7: run rows, projected as executions) ───


def _user_text_from_input(input_data: dict | None) -> str:
    """Extract a user message from an execution's input_data."""
    data = input_data or {}
    for key in ("input", "message", "task", "prompt"):
        if data.get(key):
            return str(data[key])
    if data:
        return json.dumps(data, default=str)
    return "Run the agent."


async def _load_run(db: AnyDB, execution: dict) -> dict:
    """Reload the run row behind an execution dict (or projection)."""
    run = await run_store.get_run(db, str(execution.get("id") or ""))
    if run is None:
        raise AgentError("Execution not found", status_code=404)
    return run


def _projected_status(run: dict) -> str:
    return run_store.EXECUTION_STATUS_FOR_RUN.get(run.get("status") or "pending", "pending")


def _transition_status(run: dict) -> str:
    """The status the state machine validates from.

    An approval-parked run is still an active run: it can be paused,
    cancelled or failed, exactly as the old row (which stayed RUNNING
    while the run waited) allowed. It cannot be resumed without a
    decision, same as before.
    """
    status = run.get("status") or "pending"
    return "running" if status == "awaiting_approval" else _projected_status(run)


async def create_execution(
    db: AnyDB, agent_id: str, exec_in: AgentExecutionCreate | None = None, user_id: str | None = None
) -> dict:
    """Create a new execution for an agent.

    This creates the run row directly: the returned execution id is
    the run id, and the run's execution_id points at itself. No
    second record is written. ``user_id`` is who started it, when
    known: the engine passes it to the runtime so the run's turns
    are stored as that user's memory. Scheduler and webhook triggers
    leave it empty, and those runs store no memory, same as before.
    """
    agent = await get_agent_by_id(db, agent_id)
    if agent is None:
        raise AgentNotFoundError()

    session_id = exec_in.session_id if exec_in and exec_in.session_id else str(uuid.uuid4())
    input_data = exec_in.input_data if exec_in else None

    run = await run_store.create_run(
        db, agent, _user_text_from_input(input_data),
        session_id=session_id, user_id=user_id,
    )
    # One id for both records: the run row is the execution row.
    run["execution_id"] = str(run["id"])
    run["input_data"] = input_data
    run_store.save_run(db, run)
    return run_store.project_execution(run)


async def get_execution_by_id(db: AnyDB, execution_id: str) -> dict | None:
    """Get an execution by ID (the run row, projected)."""
    run = await run_store.get_run(db, str(execution_id))
    if run is None:
        return None
    return run_store.project_execution(run)


async def list_agent_executions(
    db: AnyDB,
    agent_id: str,
    page: int = 1,
    page_size: int = 50,
    status_filter: ExecutionStatus | None = None,
) -> tuple[list[dict], int]:
    """List executions for an agent (its run rows, projected)."""
    rows, _total = await run_store.list_runs(
        db, agent_id=str(agent_id), page=1, page_size=10000,
    )
    projected = [run_store.project_execution(r) for r in rows]
    if status_filter is not None:
        projected = [r for r in projected if r.get("status") == status_filter.value]
    total = len(projected)
    start = (page - 1) * page_size
    return projected[start : start + page_size], total


async def start_execution(db: AnyDB, execution: dict) -> dict:
    """Start an execution (PENDING -> RUNNING)."""
    run = await _load_run(db, execution)
    validate_transition(ExecutionStatus(_transition_status(run)), ExecutionStatus.RUNNING)
    run["status"] = ExecutionStatus.RUNNING.value
    run["started_at"] = now_iso()
    run_store.save_run(db, run)
    return run_store.project_execution(run)


async def complete_execution(
    db: AnyDB,
    execution: dict,
    output_data: dict | None = None,
    prompt_tokens: int | None = None,
    completion_tokens: int | None = None,
    cost_usd: float | None = None,
) -> dict:
    """Complete an execution (RUNNING -> COMPLETED)."""
    run = await _load_run(db, execution)
    validate_transition(ExecutionStatus(_transition_status(run)), ExecutionStatus.COMPLETED)

    run["status"] = ExecutionStatus.COMPLETED.value
    run["completed_at"] = now_iso()
    if output_data is not None:
        run["output"] = str((output_data or {}).get("response") or "")
        if (output_data or {}).get("provider"):
            run["_provider"] = output_data["provider"]
        if (output_data or {}).get("model"):
            run["_model"] = output_data["model"]
        if (output_data or {}).get("tool_steps"):
            run["tool_calls"] = output_data["tool_steps"]
    if prompt_tokens is not None:
        run["prompt_tokens"] = prompt_tokens
    if completion_tokens is not None:
        run["completion_tokens"] = completion_tokens
    if prompt_tokens is not None and completion_tokens is not None:
        run["total_tokens"] = prompt_tokens + completion_tokens
    if cost_usd is not None:
        run["cost_usd"] = cost_usd
    run["duration_ms"] = _duration_ms(run.get("started_at"))

    run_store.save_run(db, run)
    return run_store.project_execution(run)


async def fail_execution(db: AnyDB, execution: dict, error_message: str) -> dict:
    """Fail an execution (RUNNING -> FAILED)."""
    run = await _load_run(db, execution)
    validate_transition(ExecutionStatus(_transition_status(run)), ExecutionStatus.FAILED)
    run_store.finish_run(db, run, ExecutionStatus.FAILED.value, error_message=error_message)
    return run_store.project_execution(run)


async def cancel_execution(db: AnyDB, execution: dict) -> dict:
    """Cancel an execution (any active state -> CANCELLED)."""
    run = await _load_run(db, execution)
    validate_transition(ExecutionStatus(_transition_status(run)), ExecutionStatus.CANCELLED)
    run_store.finish_run(db, run, ExecutionStatus.CANCELLED.value, error_message="Run cancelled.")
    return run_store.project_execution(run)


async def pause_execution(db: AnyDB, execution: dict) -> dict:
    """Pause an execution (RUNNING -> PAUSED)."""
    run = await _load_run(db, execution)
    validate_transition(ExecutionStatus(_transition_status(run)), ExecutionStatus.PAUSED)
    run["status"] = ExecutionStatus.PAUSED.value
    run_store.save_run(db, run)
    return run_store.project_execution(run)


async def resume_execution(db: AnyDB, execution: dict) -> dict:
    """Resume a paused execution (PAUSED -> RUNNING)."""
    run = await _load_run(db, execution)
    validate_transition(ExecutionStatus(_transition_status(run)), ExecutionStatus.RUNNING)
    run["status"] = ExecutionStatus.RUNNING.value
    run_store.save_run(db, run)
    return run_store.project_execution(run)


# ─── Session Management ─────────────────────────────


async def list_session_executions(
    db: AnyDB, session_id: str, workspace_id: str | None = None, agent_id: str | None = None
) -> list[dict]:
    """List all executions in a session, optionally scoped to a workspace."""
    rows = [r for r in db.query(run_store.RUNS, "session_id", session_id)]

    if workspace_id:
        agent_ids = {
            a["id"] for a in db.query(AGENTS, "workspace_id", str(workspace_id))
        }
        rows = [r for r in rows if r.get("agent_id") in agent_ids]

    if agent_id:
        rows = [r for r in rows if str(r.get("agent_id") or "") == str(agent_id)]

    rows.sort(key=lambda r: r.get("created_at") or "")
    return [run_store.project_execution(r) for r in rows]

