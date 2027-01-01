"""Workflow Engine service - DAG validation, execution lifecycle (Firestore-backed)."""

import copy
import json
import logging

from app.core.collections import WORKFLOW_EXECUTIONS, WORKFLOW_STATIC, WORKFLOWS
from app.core.db import AnyDB, now_iso, stamp
from app.core.enums import EventSeverity, WorkflowExecutionStatus, WorkflowStatus
from app.schemas.telemetry import TelemetryEventCreate
from app.schemas.workflow import WorkflowCreate, WorkflowUpdate
from app.services import agent_service, outbound_webhooks, prompt_service, telemetry_service
from app.services.workflow_node_registry import TRIGGER_NODE_ID, canonical_type

logger = logging.getLogger(__name__)

# Durable per-workflow key-value store (canvas C8, plan 6.2): one doc
# per key, so a workflow can hold up to 100 small values across runs.
WORKFLOW_STATIC_MAX_KEYS = 100
WORKFLOW_STATIC_MAX_VALUE_BYTES = 4096
# Types a declared flow-state key (dag_definition.state_keys) may carry.
STATE_KEY_TYPES = ("string", "number", "boolean", "object", "array", "json")


# ─── Errors ──────────────────────────────────────────


class WorkflowError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        self.message = message
        self.status_code = status_code
        super().__init__(self.message)


class WorkflowNotFoundError(WorkflowError):
    def __init__(self):
        super().__init__("Workflow not found", status_code=404)


class InvalidDAGError(WorkflowError):
    pass


# ─── DAG Validation ────────────────────────────────


def validate_dag(dag: dict | None, db=None) -> list[str]:
    """Validate a DAG definition. Returns list of validation errors (empty = valid)."""
    errors = []
    if not dag:
        return ["DAG definition is required"]

    nodes = dag.get("nodes", [])
    edges = dag.get("edges", [])

    if not nodes:
        errors.append("DAG must have at least one node")
        return errors

    node_ids = set()
    for i, node in enumerate(nodes):
        nid = node.get("id")
        if not nid:
            errors.append(f"Node {i} is missing an 'id' field")
        elif nid in node_ids:
            errors.append(f"Duplicate node id: {nid}")
        else:
            node_ids.add(nid)

        if not node.get("type"):
            errors.append(f"Node {nid or i} is missing a 'type' field")
        elif canonical_type(node.get("type")) is None:
            errors.append(f"Node {nid or i}: unknown node type '{node.get('type')}'")

        # Canvas positions ride on the node rows; the engine ignores
        # them. A position that is present must be numeric x and y.
        position = node.get("position")
        if position is not None:
            if not isinstance(position, dict):
                errors.append(
                    f"Node {nid or i}: position must be an object with numeric x and y"
                )
            elif not _is_number(position.get("x")) or not _is_number(position.get("y")):
                errors.append(
                    f"Node {nid or i}: position must be an object with numeric x and y"
                )

    for i, edge in enumerate(edges):
        source = edge.get("source")
        target = edge.get("target")
        # The trigger is a virtual node: valid as an edge source, never
        # stored in nodes, and it has no input port, so it cannot be a
        # target.
        if source and source != TRIGGER_NODE_ID and source not in node_ids:
            errors.append(f"Edge {i}: source '{source}' not found in nodes")
        if target == TRIGGER_NODE_ID:
            errors.append(f"Edge {i}: target '{target}' is the trigger, it has no input")
        elif target and target not in node_ids:
            errors.append(f"Edge {i}: target '{target}' not found in nodes")
        label = edge.get("condition")
        if label is not None:
            if str(label).lower() not in ("true", "false"):
                errors.append(
                    f"Edge {i}: condition label must be 'true' or 'false', got '{label}'"
                )
            elif source:
                source_node = next((n for n in nodes if n.get("id") == source), None)
                if source_node is not None and (source_node.get("type") or "").lower() != "condition":
                    errors.append(
                        f"Edge {i}: condition label only makes sense from a "
                        f"condition node, but '{source}' is a '{source_node.get('type')}' node"
                    )
        # Switch and router-agent edges carry `label` (the case label or
        # the scenario label). Every other edge has no label.
        edge_label = edge.get("label")
        if edge_label is not None:
            source_node = next((n for n in nodes if n.get("id") == source), None)
            if source_node is None:
                pass  # missing source is reported above
            else:
                stype = (source_node.get("type") or "").lower()
                sconfig = source_node.get("config") or {}
                if stype == "switch":
                    case_labels = {
                        str(c.get("label"))
                        for c in (sconfig.get("cases") or [])
                        if isinstance(c, dict) and c.get("label") is not None
                    }
                    allowed = case_labels | {"default"}
                    if str(edge_label) not in allowed:
                        errors.append(
                            f"Edge {i}: label '{edge_label}' is not a case of "
                            f"switch node '{source}'"
                        )
                elif stype in ("agent", "agent_call") and sconfig.get("router"):
                    scenarios = {
                        str(s) for s in (sconfig.get("scenarios") or []) if s
                    }
                    if str(edge_label) not in scenarios:
                        errors.append(
                            f"Edge {i}: label '{edge_label}' is not a scenario of "
                            f"router agent node '{source}'"
                        )
                else:
                    errors.append(
                        f"Edge {i}: label only makes sense from a switch node or "
                        f"a router agent node, but '{source}' is a '{stype}' node"
                    )

    _validate_workflow_node_configs(nodes, errors, db)
    _validate_state_keys(dag, errors)
    _validate_no_approval_in_loops(nodes, errors)

    if node_ids and _has_cycle(nodes, edges):
        errors.append("DAG contains a cycle - workflows must be acyclic")

    return errors


_APPROVAL_TYPES = ("approval_gate", "approval", "human_input")


def _validate_no_approval_in_loops(nodes: list[dict], errors: list[str], loop_name: str | None = None) -> None:
    """Approval gates cannot run inside a loop or sub-workflow body.

    The walker raises for a gate at depth > 0, so a loop that contains
    one only fails at runtime, after the earlier iterations already
    ran. Reject it at save time instead, recursing into nested loops.
    """
    for node in nodes:
        ntype = (node.get("type") or "").lower()
        config = node.get("config") or {}
        if ntype in ("loop", "iteration"):
            body = config.get("nodes") or []
            if isinstance(body, list):
                _validate_no_approval_in_loops(body, errors, loop_name=node.get("name") or node.get("id"))
        elif ntype in _APPROVAL_TYPES and loop_name is not None:
            errors.append(
                f"Node '{node.get('name') or node.get('id')}': approval gates are not "
                f"supported inside loop '{loop_name}': the loop would re-enter with stale approval state"
            )


def validate_dag_warnings(dag: dict | None) -> list[str]:
    """Non-blocking DAG warnings. A disconnected node still saves: the
    engine walks from the trigger, so a node with no edges simply never
    runs. It used to be a save error, which stranded the whole canvas
    whenever one node (e.g. a fresh duplicate or paste) had no edges
    yet, and autosave would then sit unsaved until the user left.
    Same rule as the old error: only reported when some nodes are
    connected and others are not; a DAG with no edges at all (one fresh
    node, or a blank canvas) is not "disconnected"."""
    if not dag:
        return []
    nodes = dag.get("nodes", [])
    edges = dag.get("edges", [])
    if not nodes or not edges:
        return []
    node_ids = {n.get("id") for n in nodes if n.get("id")}
    if not node_ids:
        return []
    connected: set[str] = set()
    for edge in edges:
        if edge.get("source"):
            connected.add(edge["source"])
        if edge.get("target"):
            connected.add(edge["target"])
    disconnected = node_ids - connected
    if len(disconnected) == len(node_ids):
        return []
    return [
        f"Node '{nid}' is disconnected (no incoming or outgoing edges)"
        for nid in sorted(disconnected)
    ]


async def _validate_agent_subslots(
    db: AnyDB, workspace_id: str, nodes: list[dict], errors: list[str]
) -> None:
    """Resolve agent-node tool overrides through the one registry.

    A tool id that resolves nowhere (deleted, disabled, or from another
    workspace) is a save-time error naming the id, not a mid-run
    surprise. MCP tools are listed once and reused for every ref.
    Loop bodies are checked too, same as the sync validator.
    """
    from app.services import tool_registry

    registry_tools, _unavailable = await tool_registry.list_registry_tools(
        db, str(workspace_id)
    )
    mcp_tools = [t for t in registry_tools if str(t.get("id") or "").startswith("mcp:")]

    async def check(nodes_to_check: list[dict]) -> None:
        for node in nodes_to_check:
            nid = node.get("id") or "?"
            ntype = (node.get("type") or "").lower()
            config = node.get("config") or {}
            if ntype in ("agent", "agent_call"):
                # The agent binding itself is workspace-scoped: an id
                # from another workspace used to save and run here.
                agent_id = config.get("agent_id")
                # The all-zero id is the canvas placeholder for an
                # unbound node: it saves as a draft and fails loudly
                # at run time, it is not a cross-workspace reference.
                if agent_id and str(agent_id) != "00000000-0000-0000-0000-000000000000":
                    agent = await agent_service.get_agent_by_id(db, str(agent_id))
                    if agent is None or str(agent.get("workspace_id") or "") != str(workspace_id):
                        errors.append(
                            f"Node '{nid}' ({node.get('name') or nid}): agent "
                            f"'{agent_id}' does not exist in this workspace "
                            "(deleted or from another workspace)"
                        )
                for tid in config.get("tool_ids") or []:
                    tool = await tool_registry.resolve_tool(
                        db, str(workspace_id), str(tid), mcp_tools=mcp_tools
                    )
                    if tool is None:
                        errors.append(
                            f"Node '{nid}' ({node.get('name') or nid}): tool "
                            f"'{tid}' in config.tool_ids does not resolve in "
                            "this workspace (deleted, disabled, or from "
                            "another workspace)"
                        )
            elif ntype == "team":
                team_id = node.get("team_id") or config.get("team_id")
                if team_id and str(team_id) != "00000000-0000-0000-0000-000000000000":
                    from app.services import agent_team_service

                    team = await agent_team_service.get_team_by_id(db, str(team_id))
                    if team is None or str(team.get("workspace_id") or "") != str(workspace_id):
                        errors.append(
                            f"Node '{nid}' ({node.get('name') or nid}): team "
                            f"'{team_id}' does not exist in this workspace "
                            "(deleted or from another workspace)"
                        )
            elif ntype == "prompt" and config.get("prompt_id") and str(config["prompt_id"]) != "00000000-0000-0000-0000-000000000000":
                prompt = await prompt_service.get_prompt_by_id(db, str(config["prompt_id"]))
                if prompt is None or not (
                    str(prompt.get("workspace_id") or "") == str(workspace_id)
                    or prompt.get("is_public")
                ):
                    errors.append(
                        f"Node '{nid}' ({node.get('name') or nid}): prompt "
                        f"'{config['prompt_id']}' does not exist in this "
                        "workspace (deleted or from another workspace)"
                    )
            elif ntype in ("loop", "iteration"):
                await check(config.get("nodes") or [])

    await check(nodes)


async def _validate_orchestrator_nodes(
    db: AnyDB, workspace_id: str, nodes: list[dict], errors: list[str]
) -> None:
    """Resolve orchestrator-node bindings (plan rule 5).

    An orchestrator id that resolves nowhere (deleted, or from another
    workspace) is a save-time error naming the id, not a mid-run
    surprise. Loop bodies are checked too, same as the sync validator.
    """
    from app.services import orchestrator_service

    async def check(nodes_to_check: list[dict]) -> None:
        for node in nodes_to_check:
            nid = node.get("id") or "?"
            ntype = (node.get("type") or "").lower()
            config = node.get("config") or {}
            if ntype == "orchestrator" and config.get("orchestrator_id"):
                orch = await orchestrator_service.get_orchestrator_by_id(
                    db, str(config["orchestrator_id"])
                )
                if orch is None or str(orch.get("workspace_id") or "") != str(workspace_id):
                    errors.append(
                        f"Node '{nid}' ({node.get('name') or nid}): orchestrator "
                        f"'{config['orchestrator_id']}' does not exist in this "
                        "workspace (deleted or from another workspace)"
                    )
            elif ntype in ("loop", "iteration"):
                await check(config.get("nodes") or [])

    await check(nodes)


async def _clear_rebound_agent_flags(db: AnyDB, dag: dict) -> None:
    """Drop stale ``agent_deleted`` flags from rebound nodes.

    ``agent_service.delete_agent`` marks every node bound to the
    deleted agent; when a later save rebinds a node to a live agent
    the flag would otherwise keep warning about a ghost that is
    gone. Nodes still bound to a deleted (or missing) agent keep
    the flag, so the canvas keeps warning about them. Loop and
    iteration bodies are walked too, same as the marking pass.
    """

    async def walk(nodes: list) -> None:
        for node in nodes or []:
            if not isinstance(node, dict):
                continue
            ntype = str(node.get("type") or "").lower()
            config = node.get("config") or {}
            if ntype in ("agent", "agent_call"):
                if config.get("agent_deleted") and config.get("agent_id"):
                    agent = await agent_service.get_agent_by_id(db, str(config["agent_id"]))
                    if agent is not None:
                        config.pop("agent_deleted", None)
            elif ntype in ("loop", "iteration"):
                await walk(config.get("nodes") or [])

    await walk((dag or {}).get("nodes") or [])


async def validate_dag_with_workspace(
    db: AnyDB, workspace_id: str, dag: dict | None
) -> list[str]:
    """validate_dag plus the registry check for agent-node tool overrides.

    The sync check runs first and fails fast; the registry check only
    runs on a structurally valid DAG.
    """
    errors = validate_dag(dag, db)
    if errors:
        return errors
    await _validate_agent_subslots(db, workspace_id, (dag or {}).get("nodes") or [], errors)
    await _validate_orchestrator_nodes(db, workspace_id, (dag or {}).get("nodes") or [], errors)
    return errors


_CONDITION_OPERATORS = (
    "equals", "not_equals", "contains", "not_contains",
    "starts_with", "ends_with", "greater_than", "less_than",
    "greater_or_equal", "less_or_equal", "is_empty", "is_not_empty",
)


def _validate_node_retry_policy(nid: str, config: dict, errors: list[str]) -> None:
    """Validate one node's retry and on-error policy, if it sets one."""
    retry = config.get("retry")
    if retry is not None:
        if not isinstance(retry, dict):
            errors.append(f"Node '{nid}': retry must be an object")
        else:
            attempts = retry.get("max_attempts", 1)
            if not isinstance(attempts, int) or isinstance(attempts, bool) or not 1 <= attempts <= 5:
                errors.append(f"Node '{nid}': retry max_attempts must be between 1 and 5")
            backoff = retry.get("backoff_ms", 500)
            if not isinstance(backoff, int) or isinstance(backoff, bool) or not 0 <= backoff <= 60000:
                errors.append(f"Node '{nid}': retry backoff_ms must be between 0 and 60000")
            factor = retry.get("backoff_factor", 2.0)
            if not isinstance(factor, (int, float)) or isinstance(factor, bool) or not 1 <= factor <= 10:
                errors.append(f"Node '{nid}': retry backoff_factor must be between 1 and 10")
    on_error = config.get("on_error")
    if on_error is not None:
        if str(on_error).lower() not in ("stop", "continue", "continue_with_default"):
            errors.append(
                f"Node '{nid}': on_error must be stop, continue or continue_with_default"
            )
        elif str(on_error).lower() == "continue_with_default":
            default_output = config.get("default_output")
            if default_output is None or not isinstance(default_output, dict):
                errors.append(
                    f"Node '{nid}': continue_with_default needs a default_output object"
                )


def _validate_workflow_node_configs(nodes: list[dict], errors: list[str], db=None) -> None:
    """Shape-check per-node config for the node types that need it.

    Existence of referenced prompts/workflows is checked at run time
    (they can be created after the workflow), but a node missing the
    config it needs to run at all is a save-time error.
    """
    for node in nodes:
        nid = node.get("id") or "?"
        ntype = (node.get("type") or "").lower()
        config = node.get("config") or {}
        _validate_node_retry_policy(nid, config, errors)
        if ntype in ("agent", "agent_call"):
            # C3 sub-slots: model override, memory mode, tool override.
            # Shape only here; tool ids resolve against the registry in
            # the async check (needs the db), wired into create/update.
            override = config.get("model_override")
            if override is not None:
                if not isinstance(override, dict):
                    errors.append(f"Node '{nid}': model_override must be an object")
                else:
                    provider = str(override.get("provider") or "").strip().lower()
                    if provider:
                        from app.core.enums import LLMProvider

                        if provider not in {p.value for p in LLMProvider}:
                            errors.append(
                                f"Node '{nid}': unknown model provider '{override.get('provider')}'"
                            )
                    model = override.get("model")
                    if model is not None and not str(model).strip():
                        errors.append(f"Node '{nid}': model_override.model must not be empty")
            memory = config.get("memory")
            if memory is not None:
                if not isinstance(memory, dict):
                    errors.append(f"Node '{nid}': memory must be an object")
                else:
                    mode = str(memory.get("mode") or "session").strip().lower()
                    if mode not in ("session", "workspace", "off"):
                        errors.append(
                            f"Node '{nid}': memory.mode must be session, workspace or off, "
                            f"got '{memory.get('mode')}'"
                        )
                    max_turns = memory.get("max_turns")
                    if max_turns is not None and (
                        not isinstance(max_turns, int)
                        or isinstance(max_turns, bool)
                        or not 1 <= max_turns <= 50
                    ):
                        errors.append(f"Node '{nid}': memory.max_turns must be between 1 and 50")
                    use_summaries = memory.get("use_summaries")
                    if use_summaries is not None and not isinstance(use_summaries, bool):
                        errors.append(f"Node '{nid}': memory.use_summaries must be true or false")
            tool_ids = config.get("tool_ids")
            if tool_ids is not None:
                if not isinstance(tool_ids, list) or any(
                    not isinstance(t, str) for t in tool_ids
                ):
                    errors.append(f"Node '{nid}': tool_ids must be a list of tool ids")
            # C4 router mode: the agent returns one scenario label.
            if config.get("router"):
                scenarios = config.get("scenarios")
                if not isinstance(scenarios, list) or not scenarios:
                    errors.append(
                        f"Node '{nid}': router mode needs config.scenarios with at "
                        "least one scenario label"
                    )
                elif any(not isinstance(s, str) or not s.strip() for s in scenarios):
                    errors.append(f"Node '{nid}': scenarios must be non-empty labels")
                elif len(set(scenarios)) != len(scenarios):
                    errors.append(f"Node '{nid}': scenario labels must be unique")
            gated = config.get("tools_requiring_approval")
            if gated is not None and (
                not isinstance(gated, list)
                or any(not isinstance(t, str) for t in gated)
            ):
                errors.append(
                    f"Node '{nid}': tools_requiring_approval must be a list of tool ids"
                )
        if ntype == "orchestrator":
            if not config.get("orchestrator_id"):
                errors.append(f"Node '{nid}': orchestrator node needs config.orchestrator_id")
            max_handoffs = config.get("max_handoffs")
            if max_handoffs is not None and (
                not isinstance(max_handoffs, int)
                or isinstance(max_handoffs, bool)
                or not 1 <= max_handoffs <= 25
            ):
                errors.append(f"Node '{nid}': max_handoffs must be between 1 and 25")
        if ntype == "switch":
            cases = config.get("cases")
            if not isinstance(cases, list) or not cases:
                errors.append(f"Node '{nid}': switch node needs at least one case")
            else:
                labels = []
                for case in cases:
                    if not isinstance(case, dict) or not str(case.get("label") or "").strip():
                        errors.append(f"Node '{nid}': every switch case needs a label")
                    else:
                        labels.append(str(case["label"]))
                    if "expression" not in case:
                        errors.append(
                            f"Node '{nid}': switch case '{case.get('label')}' needs an expression"
                        )
                if len(set(labels)) != len(labels):
                    errors.append(f"Node '{nid}': switch case labels must be unique")
        elif ntype == "merge":
            mode = str(config.get("mode") or "append").lower()
            if mode not in ("append", "zip", "join"):
                errors.append(
                    f"Node '{nid}': merge mode must be append, zip or join, got '{mode}'"
                )
            elif mode == "join" and not str(config.get("join_key") or "").strip():
                errors.append(f"Node '{nid}': merge mode join needs config.join_key")
            wait_for_all = config.get("wait_for_all")
            if wait_for_all is not None and not isinstance(wait_for_all, bool):
                errors.append(f"Node '{nid}': wait_for_all must be true or false")
        elif ntype == "guardrail":
            max_cost = config.get("max_cost_usd")
            if max_cost is not None and (
                not _is_number(max_cost) or max_cost <= 0
            ):
                errors.append(f"Node '{nid}': max_cost_usd must be greater than 0")
            max_tokens = config.get("max_tokens")
            if max_tokens is not None and (
                not isinstance(max_tokens, int)
                or isinstance(max_tokens, bool)
                or max_tokens <= 0
            ):
                errors.append(f"Node '{nid}': max_tokens must be greater than 0")
            block_on_pii = config.get("block_on_pii")
            if block_on_pii is not None and not isinstance(block_on_pii, bool):
                errors.append(f"Node '{nid}': block_on_pii must be true or false")
        elif ntype == "transform":
            fields = config.get("fields")
            if not isinstance(fields, list) or not fields:
                errors.append(f"Node '{nid}': transform node needs at least one field")
            else:
                for field in fields:
                    if not isinstance(field, dict) or not str(field.get("key") or "").strip():
                        errors.append(f"Node '{nid}': every transform field needs a key")
                    elif "value" not in field:
                        errors.append(
                            f"Node '{nid}': transform field '{field.get('key')}' needs a value"
                        )
            drop_others = config.get("drop_others")
            if drop_others is not None and not isinstance(drop_others, bool):
                errors.append(f"Node '{nid}': drop_others must be true or false")
            # C8: a Transform node is the only writer of workflow static
            # state (plan 6.2); the flag must be a boolean when present.
            write_static = config.get("write_static")
            if write_static is not None and not isinstance(write_static, bool):
                errors.append(f"Node '{nid}': write_static must be true or false")
        elif ntype == "wait":
            seconds = config.get("seconds")
            until = config.get("until")
            if seconds is None and until is None:
                errors.append(f"Node '{nid}': wait node needs config.seconds or config.until")
            if seconds is not None and (
                not isinstance(seconds, int)
                or isinstance(seconds, bool)
                or not 1 <= seconds <= 3600
            ):
                errors.append(f"Node '{nid}': wait seconds must be between 1 and 3600")
            if until is not None:
                from datetime import datetime

                try:
                    datetime.fromisoformat(str(until).replace("Z", "+00:00"))
                except ValueError:
                    errors.append(f"Node '{nid}': wait until must be an ISO time")
        elif ntype == "deliver":
            channel = str(config.get("channel") or "").lower()
            if channel not in ("slack", "email", "webhook", "artifact", "reply"):
                errors.append(
                    f"Node '{nid}': deliver channel must be slack, email, webhook, "
                    f"artifact or reply, got '{config.get('channel')}'"
                )
            else:
                target = str(config.get("target") or "").strip()
                if channel in ("slack", "webhook"):
                    if not target:
                        errors.append(f"Node '{nid}': deliver channel {channel} needs a target URL")
                    elif not target.startswith(("http://", "https://")):
                        errors.append(
                            f"Node '{nid}': deliver target for {channel} must be an http(s) URL"
                        )
                elif channel == "email":
                    if not target:
                        errors.append(f"Node '{nid}': deliver channel email needs a target address")
                    elif "@" not in target:
                        errors.append(f"Node '{nid}': deliver target for email must be an address")
                    else:
                        from app.services import email_service

                        if not email_service.email_enabled(db):
                            errors.append(
                                f"Node '{nid}': deliver channel email needs email "
                                "configured in Settings, Email before it can send"
                            )
                elif channel == "artifact" and not target:
                    errors.append(f"Node '{nid}': deliver channel artifact needs a target name")
        elif ntype == "artifact":
            value = config.get("value")
            if value is None or (isinstance(value, str) and not value.strip()):
                errors.append(f"Node '{nid}': artifact node needs config.value to save")
            name = config.get("name")
            if name is not None and (not isinstance(name, str) or not name.strip()):
                errors.append(f"Node '{nid}': artifact name must be a non-empty string")
        if ntype == "condition":
            expr = config.get("expression", config.get("condition"))
            if expr is None or expr == "":
                errors.append(f"Node '{nid}': condition node needs config.expression")
            elif isinstance(expr, dict):
                operator = str(expr.get("operator") or "equals").lower()
                if operator not in _CONDITION_OPERATORS:
                    errors.append(f"Node '{nid}': unknown condition operator '{operator}'")
                if "left" not in expr:
                    errors.append(f"Node '{nid}': condition expression needs a 'left' value")
        elif ntype in ("loop", "iteration"):
            if config.get("items") is None:
                errors.append(f"Node '{nid}': loop node needs config.items")
            body = config.get("nodes") or []
            if not body:
                errors.append(f"Node '{nid}': loop node needs a body in config.nodes")
            else:
                body_ids = {n.get("id") for n in body if n.get("id")}
                if len(body_ids) != len(body):
                    errors.append(f"Node '{nid}': loop body nodes need unique ids")
                for edge in config.get("edges") or []:
                    if edge.get("source") not in body_ids or edge.get("target") not in body_ids:
                        errors.append(
                            f"Node '{nid}': loop body edge references a node "
                            f"outside the body"
                        )
                # Body nodes carry the same retry/error policy as top-level
                # nodes, so validate them too.
                _validate_workflow_node_configs(body, errors, db)
            max_items = config.get("max_items", 10)
            if not isinstance(max_items, int) or isinstance(max_items, bool) or not 1 <= max_items <= 100:
                errors.append(f"Node '{nid}': loop max_items must be between 1 and 100")
        elif ntype in ("sub_workflow", "subworkflow", "workflow"):
            if not config.get("workflow_id") and not node.get("workflow_id"):
                errors.append(f"Node '{nid}': sub-workflow node needs config.workflow_id")
        elif ntype in ("tool", "tool_call"):
            # Tool nodes bind by id (T4): a rename must not silently
            # rebind a workflow, and a deleted tool must fail at save
            # time with its name, not mid-run. Nodes saved before this
            # rule still run through the name fallback in the engine.
            if not config.get("tool_id"):
                errors.append(f"Node '{nid}': tool node needs config.tool_id")
        elif ntype == "prompt":
            if not config.get("prompt_id") and not config.get("prompt"):
                errors.append(
                    f"Node '{nid}': prompt node needs config.prompt_id or an inline config.prompt"
                )


def _is_number(value) -> bool:
    """True for ints and floats (bools are not numbers here)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _has_cycle(nodes: list[dict], edges: list[dict]) -> bool:
    """Detect cycles in a directed graph using DFS."""
    adj = {n["id"]: [] for n in nodes}
    for edge in edges:
        src = edge.get("source")
        tgt = edge.get("target")
        # Edges from the virtual trigger node (or dangling edges, which
        # are reported separately) have no row in the adjacency map.
        if src in adj and tgt in adj:
            adj[src].append(tgt)

    visited = set()
    rec_stack = set()

    def dfs(node: str) -> bool:
        visited.add(node)
        rec_stack.add(node)
        for neighbor in adj.get(node, []):
            if neighbor not in visited:
                if dfs(neighbor):
                    return True
            elif neighbor in rec_stack:
                return True
        rec_stack.discard(node)
        return False

    for node in adj:
        if node not in visited:
            if dfs(node):
                return True
    return False


# ─── Workflow CRUD ────────────────────────────────


async def create_workflow(db: AnyDB, workspace_id: str, wf_in: WorkflowCreate) -> dict:
    """Create a new workflow with DAG validation."""
    from app.services import hosted_service

    hosted_service.check_creation_cap(db, str(workspace_id), "workflows")
    if wf_in.dag_definition:
        errors = await validate_dag_with_workspace(db, workspace_id, wf_in.dag_definition)
        if errors:
            raise InvalidDAGError("; ".join(errors))
    if wf_in.schedule_cron:
        from app.core.scheduler import validate_cron, validate_timezone

        try:
            validate_cron(wf_in.schedule_cron)
        except ValueError as exc:
            raise WorkflowError(str(exc))
        try:
            validate_timezone(wf_in.schedule_timezone)
        except ValueError as exc:
            raise WorkflowError(str(exc))
    _validate_trigger_config(wf_in.trigger_type, wf_in.trigger_config)

    workflow = stamp({
        "workspace_id": str(workspace_id),
        "name": wf_in.name,
        "description": wf_in.description,
        "dag_definition": wf_in.dag_definition,
        "trigger_type": wf_in.trigger_type,
        "trigger_config": wf_in.trigger_config,
        "schedule_cron": wf_in.schedule_cron,
        "schedule_timezone": (wf_in.schedule_timezone or "UTC"),
        "timeout_seconds": wf_in.timeout_seconds,
        "status": WorkflowStatus.DRAFT.value,
        "version": 1,
    })
    db.add(WORKFLOWS, workflow)
    try:
        from app.services import read_cache

        read_cache.clear_read_cache()
    except Exception:
        pass
    return workflow


async def get_workflow_by_id(db: AnyDB, workflow_id: str) -> dict | None:
    workflow = db.get(WORKFLOWS, str(workflow_id))
    if workflow is None or workflow.get("deleted_at"):
        return None
    return workflow


async def list_workspace_workflows(
    db: AnyDB, workspace_id: str, page: int = 1, page_size: int = 50
) -> tuple[list[dict], int]:
    rows = [
        r for r in db.query(WORKFLOWS, "workspace_id", str(workspace_id))
        if not r.get("deleted_at")
    ]
    rows.sort(key=lambda r: (r.get("updated_at") or "", r.get("created_at") or ""), reverse=True)
    total = len(rows)
    start = (page - 1) * page_size
    return rows[start : start + page_size], total


async def update_workflow(db: AnyDB, workflow: dict, wf_in: WorkflowUpdate) -> dict:
    update_data = wf_in.model_dump(exclude_unset=True)

    # Optimistic concurrency: a client that sends the version it based
    # its edit on gets a 409 instead of silently overwriting a newer
    # save from another tab or user. Absent when the client does not
    # send it (pin and trigger patches), so those keep working.
    expected_version = update_data.pop("expected_version", None)
    if expected_version is not None:
        current_version = workflow.get("version") or 1
        if int(expected_version) != int(current_version):
            raise WorkflowError(
                "Workflow was updated by someone else "
                f"(now version {current_version}, your edit was based on "
                f"version {expected_version}). Reload and reapply your changes.",
                status_code=409,
            )

    if "dag_definition" in update_data and update_data["dag_definition"]:
        errors = await validate_dag_with_workspace(
            db, str(workflow.get("workspace_id") or ""), update_data["dag_definition"]
        )
        if errors:
            raise InvalidDAGError("; ".join(errors))
        # A node rebound to a live agent drops its deleted-agent flag
        # (see _clear_rebound_agent_flags); a node still bound to a
        # deleted agent keeps it, so the canvas keeps warning.
        await _clear_rebound_agent_flags(db, update_data["dag_definition"])
        workflow["version"] = (workflow.get("version") or 1) + 1
    if "schedule_cron" in update_data and update_data["schedule_cron"]:
        from app.core.scheduler import validate_cron

        try:
            validate_cron(update_data["schedule_cron"])
        except ValueError as exc:
            raise WorkflowError(str(exc))
    if "schedule_timezone" in update_data and update_data["schedule_timezone"]:
        from app.core.scheduler import validate_timezone

        try:
            update_data["schedule_timezone"] = validate_timezone(update_data["schedule_timezone"])
        except ValueError as exc:
            raise WorkflowError(str(exc))
    if "trigger_type" in update_data or "trigger_config" in update_data:
        _validate_trigger_config(
            update_data.get("trigger_type", workflow.get("trigger_type")),
            update_data.get("trigger_config", workflow.get("trigger_config")),
        )

    for field, value in update_data.items():
        workflow[field] = value

    db.set(WORKFLOWS, workflow["id"], workflow)
    return workflow


async def delete_workflow(db: AnyDB, workflow: dict) -> None:
    workflow["deleted_at"] = now_iso()
    workflow["status"] = WorkflowStatus.ARCHIVED.value
    db.set(WORKFLOWS, workflow["id"], workflow)
    try:
        from app.services import read_cache

        read_cache.clear_read_cache()
    except Exception:
        pass


# ─── Workflow static state (canvas C8, plan 6.2) ──────────────


def _static_doc_id(workflow_id: str, key: str) -> str:
    return f"{workflow_id}:{key}"


def get_workflow_static(db: AnyDB, workflow_id: str) -> dict:
    """All durable static values for a workflow, as {key: value}."""
    rows = db.query(WORKFLOW_STATIC, "workflow_id", str(workflow_id))
    return {str(r.get("key")): r.get("value") for r in rows if r.get("key")}


def set_workflow_static(db: AnyDB, workflow_id: str, key: str, value) -> None:
    """Persist one static value. New keys are capped at 100 per workflow
    and every value must fit in 4 KB of JSON; updating an existing key
    never counts against the cap."""
    key = str(key or "").strip()
    if not key:
        raise WorkflowError("Static key must not be empty")
    try:
        encoded = json.dumps(value, default=str)
    except (TypeError, ValueError) as exc:
        raise WorkflowError(f"Static value for '{key}' is not JSON-serializable: {exc}")
    if len(encoded.encode("utf-8")) > WORKFLOW_STATIC_MAX_VALUE_BYTES:
        raise WorkflowError(
            f"Static value for '{key}' is larger than "
            f"{WORKFLOW_STATIC_MAX_VALUE_BYTES} bytes"
        )
    doc_id = _static_doc_id(str(workflow_id), key)
    if db.get(WORKFLOW_STATIC, doc_id) is None:
        if db.count(WORKFLOW_STATIC, "workflow_id", str(workflow_id)) >= WORKFLOW_STATIC_MAX_KEYS:
            raise WorkflowError(
                f"Workflow already has {WORKFLOW_STATIC_MAX_KEYS} static keys"
            )
    db.set(
        WORKFLOW_STATIC,
        doc_id,
        stamp({"workflow_id": str(workflow_id), "key": key, "value": value}),
    )


def delete_workflow_static(db: AnyDB, workflow_id: str, key: str) -> None:
    db.delete(WORKFLOW_STATIC, _static_doc_id(str(workflow_id), str(key)))


def _validate_state_keys(dag: dict, errors: list[str]) -> None:
    """Declared flow-state keys (plan 6.2): a list of {key, type} with
    unique keys. A Transform node may only update a declared key."""
    state_keys = dag.get("state_keys")
    if state_keys is None:
        return
    if not isinstance(state_keys, list):
        errors.append("state_keys must be a list of {key, type} entries")
        return
    seen: set[str] = set()
    for entry in state_keys:
        if not isinstance(entry, dict) or not str(entry.get("key") or "").strip():
            errors.append("every state_keys entry needs a non-empty 'key'")
            continue
        key = str(entry["key"])
        if key in seen:
            errors.append(f"state_keys has a duplicate key: '{key}'")
        seen.add(key)
        if str(entry.get("type") or "").strip().lower() not in STATE_KEY_TYPES:
            errors.append(
                f"state_keys entry '{key}': type must be one of "
                f"{', '.join(STATE_KEY_TYPES)}, got '{entry.get('type')}'"
            )


def declared_state_types(dag: dict | None) -> dict[str, str]:
    """Declared flow-state keys mapped to their declared type."""
    out: dict[str, str] = {}
    for entry in (dag or {}).get("state_keys") or []:
        if isinstance(entry, dict) and entry.get("key"):
            out[str(entry["key"])] = str(entry.get("type") or "").strip().lower()
    return out


def coerce_state_value(key: str, declared: str, value):
    """Check one flow-state write against its declared type.

    Returns (ok, stored_value, error). Template rendering produces
    strings, so a numeric or boolean string for a number or boolean
    key is coerced to the real type instead of rejected; anything
    else that does not match is a clear error naming the key, the
    declared type and what arrived. ``json`` means a structured
    value (object or array); a JSON string that parses to one is
    stored parsed.
    """
    import json as _json

    def bad():
        got = type(value).__name__ if value is not None else "null"
        return False, None, (
            f"state variable '{key}' is declared {declared} but the "
            f"workflow wrote {got}: {str(value)[:80]!r}"
        )

    if declared == "string":
        return (True, value, None) if isinstance(value, str) else bad()
    if declared == "number":
        if isinstance(value, bool):
            return bad()
        if isinstance(value, (int, float)):
            return True, value, None
        if isinstance(value, str):
            try:
                number = float(value.strip())
            except ValueError:
                return bad()
            return True, int(number) if number.is_integer() else number, None
        return bad()
    if declared == "boolean":
        if isinstance(value, bool):
            return True, value, None
        if isinstance(value, str) and value.strip().lower() in ("true", "false"):
            return True, value.strip().lower() == "true", None
        return bad()
    if declared == "object":
        return (True, value, None) if isinstance(value, dict) else bad()
    if declared == "array":
        return (True, value, None) if isinstance(value, list) else bad()
    if declared == "json":
        if isinstance(value, (dict, list)):
            return True, value, None
        if isinstance(value, str):
            try:
                parsed = _json.loads(value)
            except ValueError:
                return bad()
            if isinstance(parsed, (dict, list)):
                return True, parsed, None
        return bad()
    return True, value, None


# ─── Webhook triggers ────────────────────────────


def _gen_webhook_token() -> str:
    """Generate a URL-safe webhook secret."""
    import secrets

    return secrets.token_urlsafe(24)


async def get_or_create_webhook_token(db: AnyDB, workflow: dict) -> str:
    """Return the workflow's webhook token, generating + persisting one if absent.

    The token is stored BOTH at the top level (``webhook_token`` - enables an
    indexed Firestore lookup) and inside ``trigger_config`` for display.
    The inbound token row is kept in step so the generic webhook
    endpoint reads one lookup.
    """
    token = workflow.get("webhook_token")
    if not token:
        token = _gen_webhook_token()
        workflow["webhook_token"] = token
        cfg = dict(workflow.get("trigger_config") or {})
        cfg["webhook_token"] = token
        workflow["trigger_config"] = cfg
        db.set(WORKFLOWS, workflow["id"], workflow)
    from app.services import inbound_webhooks

    inbound_webhooks.sync_token(
        db, str(workflow.get("workspace_id") or ""), "workflow", str(workflow["id"]), token,
    )
    return token


async def rotate_webhook_token(db: AnyDB, workflow: dict) -> str:
    """Issue a new webhook token for the workflow and invalidate the
    old one immediately: the old token matches no lookup after this
    returns, so it answers 404. The token row is kept in step."""
    token = _gen_webhook_token()
    workflow["webhook_token"] = token
    cfg = dict(workflow.get("trigger_config") or {})
    cfg["webhook_token"] = token
    workflow["trigger_config"] = cfg
    db.set(WORKFLOWS, workflow["id"], workflow)
    from app.services import inbound_webhooks

    inbound_webhooks.sync_token(
        db, str(workflow.get("workspace_id") or ""), "workflow", str(workflow["id"]), token,
    )
    return token


async def find_workflow_by_webhook_token(
    db: AnyDB, token: str, include_draft: bool = False,
) -> dict | None:
    """Find a workflow whose webhook token matches (used by the
    unauthenticated inbound webhook route - the token IS the secret).

    Production only matches ACTIVE workflows: a draft's webhook 404s
    on the production path. The test path (?test=1) passes
    ``include_draft`` so a draft can be exercised before publishing.

    Uses an indexed top-level query; falls back to a scan for legacy rows that
    only carry the token inside ``trigger_config``.
    """
    statuses = (
        (WorkflowStatus.ACTIVE.value, WorkflowStatus.DRAFT.value)
        if include_draft
        else (WorkflowStatus.ACTIVE.value,)
    )
    for wf in db.query(WORKFLOWS, "webhook_token", token):
        if not wf.get("deleted_at") and wf.get("status") in statuses:
            return wf
    # Legacy fallback: rows created before the top-level field existed.
    for wf in db.query(WORKFLOWS):
        if wf.get("deleted_at") or wf.get("status") not in statuses:
            continue
        cfg = wf.get("trigger_config") or {}
        if cfg.get("webhook_token") == token and not wf.get("webhook_token"):
            return wf
    return None


# ─── Trigger config validation ─────────────────────

FORM_FIELD_TYPES = ("text", "number", "email", "textarea", "select", "checkbox")


def _validate_trigger_config(trigger_type: str | None, trigger_config: dict | None) -> None:
    """Validate the trigger config for the workflow's trigger type.

    Only the form trigger has a config shape today: ``fields`` is a
    list of ``{name, type, required}`` (type defaults to ``text``).
    Other trigger types accept any config (or none).
    """
    if (trigger_type or "") != "form" or trigger_config is None:
        return
    fields = trigger_config.get("fields")
    if fields is None:
        return
    if not isinstance(fields, list):
        raise WorkflowError("trigger_config.fields must be a list")
    seen: set[str] = set()
    for field in fields:
        if not isinstance(field, dict):
            raise WorkflowError("each form field must be an object with a name")
        name = str(field.get("name") or "").strip()
        if not name:
            raise WorkflowError("each form field needs a non-empty name")
        if name in seen:
            raise WorkflowError(f"duplicate form field name '{name}'")
        seen.add(name)
        ftype = str(field.get("type") or "text").lower()
        if ftype not in FORM_FIELD_TYPES:
            raise WorkflowError(
                f"form field '{name}' has unknown type '{ftype}' "
                f"(one of: {', '.join(FORM_FIELD_TYPES)})"
            )
        if "required" in field and not isinstance(field["required"], bool):
            raise WorkflowError(f"form field '{name}' required must be true or false")
        if ftype == "select":
            options = field.get("options")
            if not isinstance(options, list) or not options or not all(
                isinstance(o, str) and o for o in options
            ):
                raise WorkflowError(f"form field '{name}' is a select and needs non-empty options")


# ─── Execution Lifecycle ──────────────────────────


async def create_execution(
    db: AnyDB, workflow: dict, input_data: dict | None = None,
    triggered_by: str | None = None,
    trigger_source: str | None = None,
    is_test: bool = False,
    rerun_of: str | None = None,
    from_node: str | None = None,
    deliver_for_real: bool = False,
    deliver_email_to: str | None = None,
) -> dict:
    """Create a PENDING execution row.

    ``trigger_source`` records which trigger fired it (manual, webhook,
    form, schedule, test) so every execution row says how it started.
    ``is_test`` marks test executions: they run the same DAG, but
    deliver nodes stub their deliveries (plan section 7.3), and a test
    run may start from a DRAFT workflow. A live run still needs ACTIVE.
    ``rerun_of`` / ``from_node`` mark a single-node re-run (canvas
    C6, plan section 7.2): the new run replays the stored outputs of
    ``rerun_of`` up to ``from_node`` and only runs that node onward.
    ``deliver_for_real`` is the per-run override from the test drawer:
    a test run delivers to the real target only when the user confirmed
    it for that run; ``deliver_email_to`` is the address the user typed
    in the drawer, the only address a test run ever emails.
    """
    status = workflow.get("status")
    if is_test:
        if status not in (WorkflowStatus.ACTIVE.value, WorkflowStatus.DRAFT.value):
            raise WorkflowError(f"Cannot execute workflow in '{status}' status")
    elif status != WorkflowStatus.ACTIVE.value:
        raise WorkflowError(f"Cannot execute workflow in '{status}' status")

    # A test run that would exceed the hard limit is refused before it
    # starts (canvas C7, plan section 7.4): the drawer shows the same
    # pre-flight numbers, but the server is the one that enforces them.
    # Reruns estimate only the nodes from from_node onward.
    if is_test:
        preflight = await compute_test_preflight(
            db, str(workflow.get("workspace_id") or ""), workflow, from_node=from_node
        )
        if preflight["blocked"]:
            raise WorkflowError(preflight["block_reason"] or "Test run would exceed the budget")

    execution = stamp({
        "workflow_id": workflow["id"],
        "status": WorkflowExecutionStatus.PENDING.value,
        "input_data": input_data,
        "triggered_by": triggered_by or "user",
        "trigger_source": trigger_source or "manual",
        "is_test": bool(is_test),
        "rerun_of": str(rerun_of) if rerun_of else None,
        "from_node": str(from_node) if from_node else None,
        "deliver_for_real": bool(deliver_for_real),
        "deliver_email_to": (str(deliver_email_to).strip() or None) if deliver_email_to else None,
        "trigger_event": None,
        "output_data": None,
        "error_message": None,
        "started_at": None,
        "completed_at": None,
        "duration_ms": None,
        "checkpoint_path": None,
        "snapshot": None,
        "workflow_version": workflow.get("version") or 1,
        "run_definition": await _build_run_definition(db, workflow),
    })
    db.add(WORKFLOW_EXECUTIONS, execution)
    return execution


# ─── Test-run pre-flight (canvas C7, plan section 7.1) ──────────


# Builtin tools that only read (plan section 7.3). Every other tool
# writes outside AgentOS, so the drawer asks for confirmation before
# a test run calls it. Unknown or missing tools count as writes: the
# safe default is to ask.
READ_ONLY_BUILTIN_TOOL_SLUGS = frozenset({
    "web-search",
    "web-extract",
    "calculator",
    "current-datetime",
    "uuid-generator",
    "json-formatter",
    "word-counter",
    "github-search",
    "knowledge-base",
    "order-status",
})


def _downstream_node_ids(nodes: list[dict], edges: list[dict], start: str) -> set[str]:
    """``start`` plus every node reachable from it, following edges."""
    children: dict[str, list[str]] = {}
    for edge in edges or []:
        source = str(edge.get("source") or "")
        target = str(edge.get("target") or "")
        if source and target:
            children.setdefault(source, []).append(target)
    seen = {start}
    queue = [start]
    while queue:
        current = queue.pop()
        for child in children.get(current, []):
            if child not in seen:
                seen.add(child)
                queue.append(child)
    return seen


async def _node_is_write_tool(db: AnyDB, node: dict) -> bool:
    """True when a tool node writes outside AgentOS."""
    from app.services import tool_service

    config = node.get("config") or {}
    tool_id = str(config.get("tool_id") or "").strip()
    if not tool_id:
        return True
    tool = await tool_service.get_tool_by_id(db, tool_id)
    if tool is None:
        return True
    return str(tool.get("slug") or "").strip().lower() not in READ_ONLY_BUILTIN_TOOL_SLUGS


async def _agent_has_write_tool(db: AnyDB, agent: dict) -> bool:
    """True when any tool bound to the agent writes outside AgentOS."""
    from app.services import tool_service

    for tool_id in agent.get("tool_ids") or []:
        tid = str(tool_id)
        if tid.startswith("mcp:"):
            # MCP tools can write; preflight cannot prove read-only.
            return True
        tool = await tool_service.get_tool_by_id(db, tid)
        if tool is None:
            continue
        params = tool.get("parameters") or {}
        if params.get("connector_action"):
            # Connector tools carry their write flag on the row.
            if params.get("connector_write"):
                return True
            continue
        if str(tool.get("slug") or "").strip().lower() not in READ_ONLY_BUILTIN_TOOL_SLUGS:
            return True
    return False


async def _team_like_agents(db: AnyDB, workspace_id: str, node: dict) -> list[dict]:
    """Supervisor plus member agents of a team/orchestrator node."""
    from app.core.collections import AGENT_TEAMS, ORCHESTRATORS

    config = node.get("config") or {}
    ntype = (node.get("type") or "").lower()
    if ntype == "team":
        row_id = str(node.get("team_id") or config.get("team_id") or "")
        coll = AGENT_TEAMS
    else:
        row_id = str(node.get("orchestrator_id") or config.get("orchestrator_id") or "")
        coll = ORCHESTRATORS
    if not row_id:
        return []
    row = db.get(coll, row_id)
    if (
        row is None
        or row.get("deleted_at")
        or str(row.get("workspace_id") or "") != str(workspace_id)
    ):
        return []
    agent_ids = [row.get("supervisor_agent_id")]
    agent_ids += [m.get("agent_id") for m in row.get("members") or []]
    agents = []
    for agent_id in agent_ids:
        if not agent_id:
            continue
        agent = await agent_service.get_agent_by_id(db, str(agent_id))
        if agent is not None and str(agent.get("workspace_id") or "") == str(workspace_id):
            agents.append(agent)
    return agents


async def _write_nodes(
    db: AnyDB, nodes: list[dict], workspace_id: str = ""
) -> list[dict]:
    """Nodes whose run writes outside AgentOS, in DAG order.

    Deliver nodes, tool nodes that are not read-only, agent nodes
    whose bound tools write, and team/orchestrator nodes with any
    member holding a write tool. A loop or iteration counts as a
    write when any node in its body writes: one confirmation covers
    all iterations (plan section 7.3).
    """
    found: list[dict] = []
    for node in nodes or []:
        ntype = (node.get("type") or "").lower()
        config = node.get("config") or {}
        if ntype == "deliver":
            channel = str(config.get("channel") or "").lower()
            if channel in ("slack", "webhook", "email"):
                found.append(node)
        elif ntype in ("tool", "tool_call"):
            if await _node_is_write_tool(db, node):
                found.append(node)
        elif ntype in ("agent", "agent_call"):
            agent_id = str(config.get("agent_id") or "").strip()
            agent = (
                await agent_service.get_agent_by_id(db, agent_id)
                if agent_id else None
            )
            if agent is not None and (
                not workspace_id
                or str(agent.get("workspace_id") or "") == str(workspace_id)
            ):
                effective = dict(agent)
                if "tool_ids" in config:
                    effective["tool_ids"] = config.get("tool_ids") or []
                if await _agent_has_write_tool(db, effective):
                    found.append(node)
        elif ntype in ("team", "orchestrator"):
            for agent in await _team_like_agents(db, workspace_id, node):
                if await _agent_has_write_tool(db, agent):
                    found.append(node)
                    break
        elif ntype in ("loop", "iteration"):
            body = config.get("nodes") or []
            if isinstance(body, list) and await _write_nodes(
                db, body, workspace_id
            ):
                found.append(node)
    return found


def _loop_iterations(node: dict) -> int:
    config = node.get("config") or {}
    for key in ("iterations", "max_iterations", "count", "repeat"):
        value = config.get(key)
        if isinstance(value, (int, float)) and value > 0:
            return max(1, min(int(value), 100))
    items = config.get("items")
    if isinstance(items, list) and items:
        return max(1, min(len(items), 100))
    return 1


async def _estimate_nodes_cost(
    db: AnyDB, workspace_id: str, nodes: list[dict]
) -> float:
    """Cost estimate across agent, team, orchestrator and loop nodes."""
    from app.services.guardrails import estimate_call_cost_usd

    def agent_cost(agent: dict | None, config: dict) -> float:
        model = "gpt-4o"
        max_tokens = config.get("max_tokens")
        prompt_text = ""
        if agent is not None:
            model = str(agent.get("model_name") or model)
            if max_tokens is None:
                max_tokens = (agent.get("config") or {}).get("max_tokens")
            prompt_text = str(agent.get("system_prompt") or "")
        override = config.get("model_override") or {}
        if isinstance(override, dict) and override.get("model"):
            model = str(override["model"])
        if config.get("prompt"):
            prompt_text = str(config.get("prompt"))
        elif config.get("instructions"):
            prompt_text = str(config.get("instructions"))
        messages = [{"content": prompt_text}] if prompt_text else []
        try:
            return estimate_call_cost_usd(model, messages, max_tokens)
        except Exception:
            return 0.0

    total = 0.0
    for node in nodes or []:
        ntype = (node.get("type") or "").lower()
        config = node.get("config") or {}
        if ntype in ("agent", "agent_call"):
            agent = None
            agent_id = str(config.get("agent_id") or "").strip()
            if agent_id:
                candidate = await agent_service.get_agent_by_id(db, agent_id)
                # A cross-workspace agent never runs here, so it
                # must not move the estimate either.
                if candidate is not None and str(
                    candidate.get("workspace_id") or ""
                ) == str(workspace_id):
                    agent = candidate
            total += agent_cost(agent, config)
        elif ntype in ("team", "orchestrator"):
            for agent in await _team_like_agents(db, workspace_id, node):
                total += agent_cost(agent, {})
        elif ntype in ("loop", "iteration"):
            body = config.get("nodes") or []
            if isinstance(body, list):
                total += _loop_iterations(node) * await _estimate_nodes_cost(
                    db, workspace_id, body
                )
    return total


async def compute_test_preflight(
    db: AnyDB, workspace_id: str, workflow: dict, from_node: str | None = None
) -> dict:
    """Pre-flight numbers for a test run (canvas C7, plan 7.1).

    Returns the write-node list (deliver nodes, write tool nodes,
    agent/team/orchestrator nodes holding write tools, loops over
    any of those), the cost estimate for every model-calling node
    in scope with loop iterations multiplied in, and the workspace
    budget with remaining daily/monthly
    amounts. ``blocked`` is True when the estimate would exceed the
    remaining budget under a hard limit, or the limit is already hit.
    ``from_node`` scopes the estimate to a single-node re-run.
    """
    from app.services import budget_service

    dag = workflow.get("dag_definition") or {}
    nodes = dag.get("nodes") or []
    edges = dag.get("edges") or []
    scope = set(_downstream_node_ids(nodes, edges, str(from_node))) if from_node else None
    in_scope = [n for n in nodes if scope is None or n.get("id") in scope]

    write_nodes = await _write_nodes(db, in_scope, str(workspace_id))
    estimate = await _estimate_nodes_cost(db, str(workspace_id), in_scope)

    budget = budget_service.check_budget(db, workspace_id)
    budget_row = budget.get("budget") or {}
    monthly = budget.get("monthly") or {}
    daily = budget.get("daily") or {}
    monthly_limit = budget_row.get("monthly_limit_usd")
    daily_limit = budget_row.get("daily_limit_usd")
    monthly_spent = float(monthly.get("total_cost_usd") or 0.0)
    daily_spent = float(daily.get("total_cost_usd") or 0.0)
    monthly_remaining = (float(monthly_limit) - monthly_spent) if monthly_limit is not None else None
    daily_remaining = (float(daily_limit) - daily_spent) if daily_limit is not None else None
    hard_limit = bool(budget_row.get("hard_limit"))
    blocked = False
    block_reason = None
    if hard_limit and bool(budget.get("blocked")):
        blocked = True
        block_reason = "The workspace budget hard limit is already hit, so no test run can start."
    elif hard_limit and monthly_remaining is not None and estimate > monthly_remaining:
        blocked = True
        block_reason = (
            f"This test run would cost about ${estimate:.4f}, but only "
            f"${monthly_remaining:.4f} is left of the monthly budget."
        )
    elif hard_limit and daily_remaining is not None and estimate > daily_remaining:
        blocked = True
        block_reason = (
            f"This test run would cost about ${estimate:.4f}, but only "
            f"${daily_remaining:.4f} is left of the daily budget."
        )

    return {
        "write_nodes": [
            {
                "node_id": str(n.get("id")),
                "node_type": str(n.get("type") or ""),
                "name": str(n.get("name") or n.get("id")),
                "channel": str((n.get("config") or {}).get("channel") or "")
                if str(n.get("type") or "").lower() == "deliver"
                else None,
            }
            for n in write_nodes
        ],
        "estimate_usd": round(estimate, 8),
        "budget": {
            "monthly_limit_usd": monthly_limit,
            "monthly_spent_usd": monthly_spent,
            "monthly_remaining_usd": monthly_remaining,
            "daily_limit_usd": daily_limit,
            "daily_spent_usd": daily_spent,
            "daily_remaining_usd": daily_remaining,
            "hard_limit": hard_limit,
            "blocked": bool(budget.get("blocked")),
        },
        "blocked": blocked,
        "block_reason": block_reason,
    }


async def _resolve_agent_by_name(db: AnyDB, workspace_id: str, name: str) -> dict | None:
    for row in db.query(agent_service.AGENTS, "workspace_id", str(workspace_id)):
        if row.get("deleted_at"):
            continue
        if (row.get("name") or "").strip().lower() == name.strip().lower():
            return row
    return None


async def _build_run_definition(db: AnyDB, workflow: dict) -> dict:
    """Freeze what this run will use, at run start.

    The DAG, the workflow version, and every agent node and prompt node
    the run touches are copied onto the execution row before it runs.
    A mid-run edit to the workflow, an agent, or a prompt then changes
    the next run, never the one already going. The engine reads the
    snapshot first and falls back to the live workflow only for rows
    created before snapshots existed.
    """
    dag = copy.deepcopy(workflow.get("dag_definition") or {})
    definition = {
        "dag_definition": dag,
        "workflow_version": workflow.get("version") or 1,
        "workflow_name": workflow.get("name"),
        "workspace_id": workflow.get("workspace_id"),
        "agents": {},
        "prompts": {},
        # C3: per-agent-node sub-slots, frozen at run start. The DAG
        # config is already frozen by the deep copy above; this adds the
        # resolved tool list, so a mid-run rename or delete of a tool
        # never changes what the running execution uses. The engine reads
        # sub-slots first and falls back to the node config for rows
        # created before sub-slots existed.
        "agent_subslots": {},
    }
    workspace_id = str(workflow.get("workspace_id") or "")
    mcp_tools: list[dict] | None = None
    for node in dag.get("nodes") or []:
        node_id = node.get("id")
        if not node_id:
            continue
        config = node.get("config") or {}
        ntype = (node.get("type") or "").lower()
        if ntype in ("agent", "agent_call"):
            subslots: dict = {}
            if config.get("model_override") is not None:
                subslots["model_override"] = copy.deepcopy(config["model_override"])
            if config.get("memory") is not None:
                subslots["memory"] = copy.deepcopy(config["memory"])
            if config.get("tool_ids") is not None:
                from app.services import tool_registry

                if mcp_tools is None:
                    _all, _unavailable = await tool_registry.list_registry_tools(
                        db, workspace_id
                    )
                    mcp_tools = [
                        t for t in _all if str(t.get("id") or "").startswith("mcp:")
                    ]
                resolved: list[str] = []
                for tid in config.get("tool_ids") or []:
                    tool = await tool_registry.resolve_tool(
                        db, workspace_id, str(tid), mcp_tools=mcp_tools
                    )
                    # Unresolvable here (deleted after save) keeps its raw
                    # id: the engine's fail-fast tool check then fails the
                    # run with a trace naming it, instead of the snapshot
                    # silently dropping a tool the user configured.
                    resolved.append(str(tool["id"]) if tool else str(tid))
                subslots["tool_ids"] = resolved
            if subslots:
                definition["agent_subslots"][node_id] = subslots
            agent = None
            if config.get("agent_id"):
                agent = await agent_service.get_agent_by_id(db, str(config["agent_id"]))
                if agent is not None and str(agent.get("workspace_id") or "") != workspace_id:
                    # Cross-workspace binding (saved before the save
                    # check, or moved): never snapshot or run it here.
                    agent = None
            if agent is None and node.get("name"):
                agent = await _resolve_agent_by_name(db, workspace_id, str(node["name"]))
            if agent is not None:
                definition["agents"][node_id] = {
                    key: agent.get(key)
                    for key in (
                        "id", "workspace_id", "name", "system_prompt",
                        "prompt_id", "prompt_version",
                        "model_provider", "model_name", "temperature",
                        "max_tokens", "config", "tool_ids", "version",
                        "status",
                    )
                }
        elif ntype == "prompt" and config.get("prompt_id"):
            prompt = await prompt_service.get_prompt_by_id(db, str(config["prompt_id"]))
            if prompt is not None and not (
                str(prompt.get("workspace_id") or "") == workspace_id
                or prompt.get("is_public")
            ):
                prompt = None
            if prompt is not None:
                version = await prompt_service.get_current_version(db, prompt)
                definition["prompts"][node_id] = {
                    "prompt_id": str(prompt["id"]),
                    "version": prompt.get("current_version"),
                    "content": version.get("content") if version else None,
                    "name": prompt.get("name"),
                }
    return definition


async def get_execution(db: AnyDB, execution_id: str) -> dict | None:
    return db.get(WORKFLOW_EXECUTIONS, str(execution_id))


async def list_execution_child_runs(db: AnyDB, execution_id: str) -> list[dict]:
    """Child agent runs of one workflow execution, for the runs list.

    Child agent runs carry parent_run_id equal to the workflow
    execution id, not a run id, so they surfaced only inside graph
    node outputs and the trace endpoint. This gathers both: runs
    whose parent_run_id is the execution id, plus runs named in graph
    node outputs (team-node parents) and their child_run_ids members,
    each once, newest first.
    """
    from app.services import execution_graph_service, run_store

    runs: list[dict] = []
    seen: set[str] = set()

    def _add(row: dict | None) -> None:
        if row is None or str(row["id"]) in seen:
            return
        seen.add(str(row["id"]))
        runs.append(row)

    for row in db.query(run_store.RUNS, "parent_run_id", str(execution_id)):
        _add(row)
    nodes, _stats = await execution_graph_service.get_execution_graph(db, str(execution_id))
    for node in nodes:
        output = node.get("output_data") or {}
        for key in ("run_id", "team_run_id"):
            if output.get(key):
                child = await run_store.get_run(db, str(output[key]))
                _add(child)
                if child is not None:
                    for member_id in child.get("child_run_ids") or []:
                        _add(await run_store.get_run(db, str(member_id)))
    runs.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return [
        {
            "run_id": str(r["id"]),
            "agent_id": str(r.get("agent_id") or "") if r.get("agent_id") else None,
            "agent_name": r.get("agent_name"),
            "status": r.get("status"),
            "total_tokens": r.get("total_tokens") or 0,
            "cost_usd": r.get("cost_usd") or 0.0,
            "created_at": r.get("created_at"),
        }
        for r in runs
    ]


async def list_executions(
    db: AnyDB, workflow_id: str, page: int = 1, page_size: int = 50,
    is_test: bool | None = None,
) -> tuple[list[dict], int]:
    rows = db.query(WORKFLOW_EXECUTIONS, "workflow_id", str(workflow_id))
    if is_test is not None:
        rows = [r for r in rows if bool(r.get("is_test")) is is_test]
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    total = len(rows)
    start = (page - 1) * page_size
    return rows[start : start + page_size], total


async def list_workspace_executions(
    db: AnyDB, workspace_id: str, page: int = 1, page_size: int = 20
) -> tuple[list[dict], int]:
    """Recent executions across every workflow in a workspace, newest first.

    Each row carries its workflow name so the Execution Graphs picker can
    show what ran without a second lookup per row.
    """
    # Every workflow, not the first 100 by updated_at (#538): a run
    # of an older workflow was omitted from the graphs picker even
    # though it was the newest execution in the workspace. The list
    # helper already loads all rows before slicing.
    workflows, _ = await list_workspace_workflows(db, workspace_id, page=1, page_size=100000)
    rows: list[dict] = []
    for wf in workflows:
        wf_rows, _ = await list_executions(db, str(wf["id"]), page=1, page_size=page_size)
        for row in wf_rows:
            rows.append({**row, "workflow_name": wf.get("name")})
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    total = len(rows)
    start = (page - 1) * page_size
    return rows[start : start + page_size], total


async def start_execution(db: AnyDB, execution: dict) -> dict:
    if execution.get("status") != WorkflowExecutionStatus.PENDING.value:
        raise WorkflowError(f"Cannot start execution in '{execution.get('status')}' status")
    execution["status"] = WorkflowExecutionStatus.RUNNING.value
    execution["started_at"] = now_iso()
    db.set(WORKFLOW_EXECUTIONS, execution["id"], execution)
    return execution


async def rerun_execution_node(
    db: AnyDB,
    workflow: dict,
    execution: dict,
    node_id: str,
    input_override: dict | None = None,
    triggered_by: str | None = None,
) -> dict:
    """Re-run one node of a finished execution (canvas C6, plan 7.2).

    The new execution is a test run: it inherits the original's
    trigger source, records ``rerun_of`` and ``from_node``, and the
    engine replays the original's stored outputs for every node
    before ``from_node`` instead of running them again, so a re-run
    never repeats an upstream side effect. ``input_override`` replaces
    the run input the re-run node sees; without it the original input
    is reused. Only a finished run (completed or failed) can be
    re-run, and the node must exist in the run's frozen DAG.
    """
    status = execution.get("status")
    if status not in (
        WorkflowExecutionStatus.COMPLETED.value,
        WorkflowExecutionStatus.FAILED.value,
    ):
        raise WorkflowError(
            f"Cannot re-run a node of an execution in '{status}' status"
        )
    run_definition = execution.get("run_definition") or {}
    dag = run_definition.get("dag_definition") or workflow.get("dag_definition") or {}
    node_ids = {n.get("id") for n in (dag.get("nodes") or []) if n.get("id")}
    if str(node_id) not in node_ids:
        raise WorkflowError(f"Node '{node_id}' is not in this workflow")
    new_execution = await create_execution(
        db,
        workflow,
        input_data=(
            input_override
            if input_override is not None
            else execution.get("input_data")
        ),
        triggered_by=triggered_by,
        trigger_source=execution.get("trigger_source") or "manual",
        is_test=True,
        rerun_of=str(execution["id"]),
        from_node=str(node_id),
    )
    new_execution = await start_execution(db, new_execution)
    # Local import: execution_engine imports this module at the top,
    # so the engine can only be pulled in once the call is running.
    from app.services.execution_engine import run_workflow_execution, schedule

    from app.services import run_queue

    schedule(
        db,
        lambda: run_workflow_execution(
            db,
            str(new_execution["id"]),
            from_node=str(node_id),
            input_override=input_override,
        ),
        job=run_queue.descriptor(
            "workflow_execution", new_execution["id"], workflow.get("workspace_id"),
            {"from_node": str(node_id), "input_override": input_override},
        ),
    )
    return new_execution


async def complete_execution(db: AnyDB, execution: dict, output_data: dict | None = None) -> dict:
    if execution.get("status") != WorkflowExecutionStatus.RUNNING.value:
        raise WorkflowError(f"Cannot complete execution in '{execution.get('status')}' status")
    execution["status"] = WorkflowExecutionStatus.COMPLETED.value
    execution["completed_at"] = now_iso()
    execution["output_data"] = output_data
    if execution.get("started_at"):
        from datetime import datetime, timezone
        try:
            start = datetime.fromisoformat(execution["started_at"].replace("Z", "+00:00"))
            execution["duration_ms"] = int((datetime.now(timezone.utc) - start).total_seconds() * 1000)
        except Exception:
            pass
    db.set(WORKFLOW_EXECUTIONS, execution["id"], execution)
    return execution


async def fail_execution(db: AnyDB, execution: dict, error: str) -> dict:
    if execution.get("status") not in (
        WorkflowExecutionStatus.RUNNING.value,
        WorkflowExecutionStatus.PENDING.value,
    ):
        raise WorkflowError(f"Cannot fail execution in '{execution.get('status')}' status")
    execution["status"] = WorkflowExecutionStatus.FAILED.value
    execution["completed_at"] = now_iso()
    execution["error_message"] = error
    if execution.get("started_at"):
        from datetime import datetime, timezone
        try:
            start = datetime.fromisoformat(execution["started_at"].replace("Z", "+00:00"))
            execution["duration_ms"] = int((datetime.now(timezone.utc) - start).total_seconds() * 1000)
        except Exception:
            pass
    db.set(WORKFLOW_EXECUTIONS, execution["id"], execution)
    return execution


async def emit_execution_event(
    db: AnyDB, execution: dict, status: str, error: str | None = None
) -> None:
    """Telemetry event + webhook fan-out for a workflow execution that
    reached a non-running state outside the engine walk (pause, cancel,
    reaper). Best-effort: a missing workflow row or a dead subscriber
    never fails the caller. The engine walk records its own completed /
    failed events; this is only for the paths that flip the row
    directly, so a paused or cancelled execution shows up in
    Telemetry and in webhook subscriptions instead of only in the row.
    """
    try:
        workflow = await get_workflow_by_id(db, str(execution.get("workflow_id") or ""))
    except Exception:  # noqa: BLE001 - a missing workflow skips the fan-out, not the flip
        workflow = None
    workspace_id = workflow.get("workspace_id") if workflow else None
    if not workspace_id:
        # Workflow row gone (deleted mid-run): the frozen run
        # definition still knows the workspace, so telemetry and
        # webhooks land in the right place instead of nowhere.
        workspace_id = (execution.get("run_definition") or {}).get("workspace_id")
    try:
        await telemetry_service.create_event(
            db,
            workspace_id,
            TelemetryEventCreate(
                event_name=f"workflow_execution_{status}",
                event_type="execution",
                severity=EventSeverity.ERROR if status == "failed" else EventSeverity.INFO,
                attributes={
                    "workflow_id": str(execution.get("workflow_id") or ""),
                    "workflow_name": workflow.get("name") if workflow else None,
                },
                duration_ms=execution.get("duration_ms"),
                error_message=(error or "")[:500] if error else None,
                cost_usd=execution.get("total_cost_usd") or 0.0,
            ),
            execution_id=str(execution["id"]),
        )
    except Exception as exc:  # noqa: BLE001 - telemetry must not fail the flip
        logger.warning("workflow telemetry record failed: %s", exc)
    if not workspace_id:
        return
    try:
        await outbound_webhooks.notify_run_finished(
            db,
            str(workspace_id),
            outbound_webhooks.run_event_for_status(status),
            {
                "run_id": str(execution["id"]),
                "id": str(execution["id"]),
                "status": status,
                "output": (execution.get("output_data") or {}).get("results"),
                "error": error,
                "workflow_id": str(execution.get("workflow_id") or ""),
                "execution_id": str(execution["id"]),
            },
        )
    except Exception as exc:  # noqa: BLE001 - a dead subscriber never fails the flip
        logger.warning("workflow run event dispatch failed: %s", exc)


async def pause_execution(db: AnyDB, execution: dict) -> dict:
    if execution.get("status") != WorkflowExecutionStatus.RUNNING.value:
        raise WorkflowError(f"Cannot pause execution in '{execution.get('status')}' status")
    execution["status"] = WorkflowExecutionStatus.PAUSED.value
    db.set(WORKFLOW_EXECUTIONS, execution["id"], execution)
    await emit_execution_event(db, execution, WorkflowExecutionStatus.PAUSED.value)
    return execution


async def resume_execution(db: AnyDB, execution: dict) -> dict:
    if execution.get("status") != WorkflowExecutionStatus.PAUSED.value:
        raise WorkflowError(f"Cannot resume execution in '{execution.get('status')}' status")
    execution["status"] = WorkflowExecutionStatus.RUNNING.value
    db.set(WORKFLOW_EXECUTIONS, execution["id"], execution)
    return execution


async def cancel_execution(db: AnyDB, execution: dict) -> dict:
    if execution.get("status") not in (
        WorkflowExecutionStatus.PENDING.value,
        WorkflowExecutionStatus.RUNNING.value,
        WorkflowExecutionStatus.AWAITING_APPROVAL.value,
    ):
        raise WorkflowError(f"Cannot cancel execution in '{execution.get('status')}' status")
    execution["status"] = WorkflowExecutionStatus.CANCELLED.value
    execution["completed_at"] = now_iso()
    if execution.get("started_at"):
        from datetime import datetime, timezone
        try:
            start = datetime.fromisoformat(execution["started_at"].replace("Z", "+00:00"))
            execution["duration_ms"] = int((datetime.now(timezone.utc) - start).total_seconds() * 1000)
        except Exception:
            pass
    # Cancel the in-flight child agent runs first: their spend stops
    # here, so the totals written below stay correct instead of going
    # stale while children keep running after the parent is gone.
    try:
        from app.services import agent_runtime

        await agent_runtime.cancel_child_runs(db, str(execution["id"]))
    except Exception:  # noqa: BLE001 - child cancel never fails the parent cancel
        pass
    # T10 G7: a cancelled run still finishes, so it carries the same
    # write-once totals as a completed or failed one: child-run ledger
    # sums plus the remaining graph spend, as they stand at cancel time.
    try:
        from app.services.execution_engine import _workflow_finish_totals

        totals = await _workflow_finish_totals(db, execution)
        execution["total_tokens"] = totals["total_tokens"]
        execution["total_cost_usd"] = totals["total_cost_usd"]
    except Exception:
        pass
    db.set(WORKFLOW_EXECUTIONS, execution["id"], execution)
    await emit_execution_event(db, execution, WorkflowExecutionStatus.CANCELLED.value)
    return execution


async def request_approval(db: AnyDB, execution: dict) -> dict:
    execution["status"] = WorkflowExecutionStatus.AWAITING_APPROVAL.value
    db.set(WORKFLOW_EXECUTIONS, execution["id"], execution)
    return execution


async def approve_execution(
    db: AnyDB, execution: dict, decision: dict | None = None,
    decided_by: str | None = None,
) -> dict:
    if execution.get("status") != WorkflowExecutionStatus.AWAITING_APPROVAL.value:
        raise WorkflowError(f"Cannot approve execution in '{execution.get('status')}' status")
    wf = await get_workflow_by_id(db, execution["workflow_id"])
    if wf and wf.get("status") != WorkflowStatus.ACTIVE.value:
        raise WorkflowError(f"Cannot approve - workflow is '{wf.get('status')}', must be 'active'")
    # Tool-level approval: the parked agent run carries the decision,
    # so the resumed node continues it instead of starting over.
    # Approve is the default (plain approval gates pass no decision).
    pending_run_id = (execution.get("snapshot") or {}).get("pending_agent_run_id")
    if pending_run_id:
        from app.services import run_store

        parked_run = await run_store.get_run(db, str(pending_run_id))
        if parked_run is not None and parked_run.get("status") in (
            "paused", "awaiting_approval",
        ):
            choice = (decision or {}).get("decision") or "approve"
            if choice not in ("approve", "reject"):
                raise WorkflowError(f"Unknown approval decision '{choice}'")
            parked_run["approval_decision"] = {
                "decision": choice,
                "note": (decision or {}).get("note") or "",
                "decided_by": decided_by or (decision or {}).get("decided_by"),
                "decided_at": now_iso(),
            }
            run_store.save_run(db, parked_run)
    # T10 G6: a parked tool node carries the decision on the snapshot
    # instead, and the resumed node reads it there. Reject is not
    # decided here; the node fails with the rejection on resume.
    elif (execution.get("snapshot") or {}).get("pending_tool"):
        choice = (decision or {}).get("decision") or "approve"
        if choice not in ("approve", "reject"):
            raise WorkflowError(f"Unknown approval decision '{choice}'")
        snapshot = dict(execution.get("snapshot") or {})
        snapshot["pending_tool_decision"] = {
            "decision": choice,
            "note": (decision or {}).get("note") or "",
            "decided_by": decided_by or (decision or {}).get("decided_by"),
            "decided_at": now_iso(),
        }
        execution["snapshot"] = snapshot
    execution["status"] = WorkflowExecutionStatus.RUNNING.value
    db.set(WORKFLOW_EXECUTIONS, execution["id"], execution)
    return execution
