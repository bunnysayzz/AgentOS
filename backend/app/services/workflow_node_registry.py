"""Workflow node registry: one source of truth for canvas node types.

Used by backend validation (``validate_dag`` in ``workflow_service``) and
by the frontend palette through ``GET /workflows/node-types``. A node type
the engine cannot run is never offered in the palette and never passes
validation.

Each entry carries ``type``, ``group``, ``label``, ``handles`` (in/out
counts and labels), ``required_config`` (keys the validator requires),
``config_schema`` (JSON Schema the inspector renders fields from),
``engine_runner`` (function name in ``execution_engine``, or the inline
handling for the approval gate, or None for the non-executable Note), and
``available`` (True when the runner exists in the engine today; the
Note type is never available because it is not executable).

Legacy type aliases (``iteration``, ``subworkflow``, ``tool_call`` and
friends) are accepted by validation and map to their canonical type, so
workflows saved before this registry keep validating. The engine already
accepts the same aliases.
"""

# Palette group order.
GROUP_ORDER = ["Agents", "Logic", "Data", "Delivery", "Control"]

# Legacy type names the engine already accepts, mapped to canonical types.
ALIASES = {
    "agent_call": "agent",
    "tool_call": "tool",
    "webhook": "tool",
    "iteration": "loop",
    "subworkflow": "sub_workflow",
    "workflow": "sub_workflow",
    "approval_gate": "approval",
    "human_input": "approval",
}

# The virtual trigger node: valid as an edge source, never stored in nodes.
TRIGGER_NODE_ID = "trigger"


def _schema(properties, required=None, description=None):
    schema = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    if description:
        schema["description"] = description
    return schema


NODE_TYPES = [
    {
        "type": "agent",
        "group": "Agents",
        "label": "Agent",
        "handles": {"in": 1, "out": 1},
        "required_config": [],
        "config_schema": _schema(
            {
                "agent_id": {"type": "string", "description": "Agent to run (or name for legacy rows)"},
                "input": {"type": "string", "description": "Input template, e.g. {{trigger.form.name}}"},
                "store_memory": {"type": "boolean"},
                "max_tokens_per_call": {"type": "integer"},
                "model_override": {
                    "type": "object",
                    "properties": {
                        "provider": {"type": "string"},
                        "model": {"type": "string"},
                    },
                },
                "memory": {
                    "type": "object",
                    "properties": {
                        "mode": {"type": "string", "enum": ["session", "workspace", "off"]},
                        "max_turns": {"type": "integer"},
                        "use_summaries": {"type": "boolean"},
                    },
                },
                "tool_ids": {"type": "array", "items": {"type": "string"}},
                "router": {"type": "boolean", "description": "Router mode: return one scenario label"},
                "scenarios": {"type": "array", "items": {"type": "string"}},
                "tools_requiring_approval": {"type": "array", "items": {"type": "string"}},
            },
        ),
        "engine_runner": "_run_workflow_agent",
        "available": True,
    },
    {
        "type": "orchestrator",
        "group": "Agents",
        "label": "Orchestrator",
        "handles": {"in": 1, "out": 1},
        "required_config": ["orchestrator_id"],
        "config_schema": _schema(
            {
                "orchestrator_id": {"type": "string"},
                "input": {"type": "string", "description": "Input template"},
                "max_handoffs": {"type": "integer"},
            },
            required=["orchestrator_id"],
        ),
        "engine_runner": "_run_workflow_orchestrator",
        "available": True,
    },
    {
        "type": "team",
        "group": "Agents",
        "label": "Team",
        "handles": {"in": 1, "out": 1},
        "required_config": [],
        "config_schema": _schema(
            {
                "team_id": {"type": "string", "description": "Team to run (or name for legacy rows)"},
                "input": {"type": "string", "description": "Input template"},
            },
        ),
        "engine_runner": "_run_workflow_team",
        "available": True,
    },
    {
        "type": "sub_workflow",
        "group": "Agents",
        "label": "Sub-workflow",
        "handles": {"in": 1, "out": 1},
        "required_config": ["workflow_id"],
        "config_schema": _schema(
            {
                "workflow_id": {"type": "string"},
                "input": {"type": "string", "description": "Input template"},
            },
            required=["workflow_id"],
        ),
        "engine_runner": "_run_workflow_sub_workflow",
        "available": True,
    },
    {
        "type": "condition",
        "group": "Logic",
        "label": "Condition (IF)",
        "handles": {"in": 1, "out": 2, "out_labels": ["true", "false"]},
        "required_config": ["expression"],
        "config_schema": _schema(
            {
                "expression": {
                    "description": "Operator + left + right, or a plain string template",
                },
            },
            required=["expression"],
        ),
        "engine_runner": "_run_workflow_condition",
        "available": True,
    },
    {
        "type": "switch",
        "group": "Logic",
        "label": "Switch",
        "handles": {"in": 1, "out": None, "out_labels": ["case", "default"]},
        "required_config": ["cases"],
        "config_schema": _schema(
            {
                "cases": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "label": {"type": "string"},
                            "expression": {},
                        },
                    },
                },
                "default": {"type": "string"},
            },
            required=["cases"],
        ),
        "engine_runner": "_run_workflow_switch",
        "available": True,
    },
    {
        "type": "merge",
        "group": "Logic",
        "label": "Merge",
        "handles": {"in": None, "out": 1},
        "required_config": [],
        "config_schema": _schema(
            {
                "mode": {"type": "string", "enum": ["append", "zip", "join"]},
                "wait_for_all": {"type": "boolean"},
                "join_key": {"type": "string", "description": "Field to match on in join mode"},
            },
        ),
        "engine_runner": "_run_workflow_merge",
        "available": True,
    },
    {
        "type": "loop",
        "group": "Logic",
        "label": "Loop",
        "handles": {"in": 1, "out": 1, "body": True},
        "required_config": ["items", "nodes"],
        "config_schema": _schema(
            {
                "items": {"description": "Template or list to iterate"},
                "nodes": {"type": "array", "description": "Nested body nodes"},
                "edges": {"type": "array", "description": "Nested body edges"},
                "max_items": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            required=["items", "nodes"],
        ),
        "engine_runner": "_run_workflow_loop",
        "available": True,
    },
    {
        "type": "tool",
        "group": "Data",
        "label": "Tool",
        "handles": {"in": 1, "out": 1},
        "required_config": ["tool_id"],
        "config_schema": _schema(
            {
                "tool_id": {"type": "string"},
                "parameters": {"type": "object", "description": "Tool parameters, template values allowed"},
            },
            required=["tool_id"],
        ),
        "engine_runner": "_run_workflow_tool",
        "available": True,
    },
    {
        "type": "prompt",
        "group": "Data",
        "label": "Prompt",
        "handles": {"in": 1, "out": 1},
        "required_config": [],
        "config_schema": _schema(
            {
                "prompt_id": {"type": "string"},
                "prompt": {"type": "string", "description": "Inline prompt (alternative to prompt_id)"},
                "version": {"type": "integer", "description": "Pinned at run start by the snapshot"},
            },
        ),
        "engine_runner": "_run_workflow_prompt",
        "available": True,
    },
    {
        "type": "transform",
        "group": "Data",
        "label": "Transform (Set fields)",
        "handles": {"in": 1, "out": 1},
        "required_config": ["fields"],
        "config_schema": _schema(
            {
                "fields": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "key": {"type": "string"},
                            "value": {},
                        },
                    },
                },
                "drop_others": {"type": "boolean"},
                "write_static": {
                    "type": "boolean",
                    "description": "Persist the set fields as workflow static state, readable later as {{static.key}}",
                },
            },
            required=["fields"],
        ),
        "engine_runner": "_run_workflow_transform",
        "available": True,
    },
    {
        "type": "artifact",
        "group": "Delivery",
        "label": "Save artifact",
        "handles": {"in": 1, "out": 1},
        "required_config": ["value"],
        "config_schema": _schema(
            {
                "name": {"type": "string", "description": "Artifact name, template allowed"},
                "value": {"type": "string", "description": "Value to save, template allowed, e.g. {{a1.output}}"},
                "content_type": {"type": "string", "description": "Content type, default text/plain"},
            },
            required=["value"],
        ),
        "engine_runner": "_run_workflow_artifact",
        "available": True,
    },
    {
        "type": "deliver",
        "group": "Delivery",
        "label": "Deliver",
        "handles": {"in": 1, "out": 1},
        "required_config": ["channel"],
        "config_schema": _schema(
            {
                "channel": {"type": "string", "enum": ["slack", "email", "webhook", "artifact", "reply"]},
                "target": {"type": "string", "description": "Webhook URL / channel / address / artifact name"},
                "message": {"type": "string", "description": "Message template"},
                "test_target": {"type": "string", "description": "Delivery target used by test runs"},
            },
            required=["channel"],
        ),
        "engine_runner": "_run_workflow_deliver",
        "available": True,
    },
    {
        "type": "approval",
        "group": "Control",
        "label": "Approval",
        "handles": {"in": 1, "out": 1},
        "required_config": [],
        "config_schema": _schema(
            {
                "message": {"type": "string"},
                "approvers": {"type": "array", "items": {"type": "string"}},
                "timeout_seconds": {"type": "integer"},
            },
        ),
        # Handled inline in _execute_workflow_node (approval gate), not a
        # separate runner function.
        "engine_runner": "approval_gate",
        "available": True,
    },
    {
        "type": "guardrail",
        "group": "Control",
        "label": "Guardrail",
        "handles": {"in": 1, "out": 1},
        "required_config": [],
        "config_schema": _schema(
            {
                "max_cost_usd": {"type": "number"},
                "max_tokens": {"type": "integer"},
                "block_on_pii": {"type": "boolean"},
            },
        ),
        "engine_runner": "_run_workflow_guardrail",
        "available": True,
    },
    {
        "type": "wait",
        "group": "Control",
        "label": "Wait",
        "handles": {"in": 1, "out": 1},
        "required_config": [],
        "config_schema": _schema(
            {
                "seconds": {"type": "integer", "maximum": 3600},
                "until": {"type": "string", "description": "ISO time to wait until"},
            },
        ),
        "engine_runner": "_run_workflow_wait",
        "available": True,
    },
    {
        "type": "note",
        "group": None,
        "label": "Note",
        "handles": {"in": 0, "out": 0},
        "required_config": [],
        "config_schema": _schema(
            {
                "text": {"type": "string"},
            },
        ),
        # Non-executable: stored in dag.notes, rendered as a sticky note.
        "engine_runner": None,
        "available": False,
    },
]

_NODE_TYPES_BY_TYPE = {entry["type"]: entry for entry in NODE_TYPES}


def canonical_type(ntype: str | None) -> str | None:
    """Map a node type (or legacy alias) to its canonical registry type.

    Returns None when the type is not known at all.
    """
    if not ntype:
        return None
    lowered = str(ntype).lower()
    if lowered in _NODE_TYPES_BY_TYPE:
        return lowered
    return ALIASES.get(lowered)


def get_node_type(ntype: str | None) -> dict | None:
    """Registry entry for a node type (or legacy alias), else None."""
    canonical = canonical_type(ntype)
    if canonical is None:
        return None
    return _NODE_TYPES_BY_TYPE[canonical]


def list_node_types(db=None) -> list[dict]:
    """Registry entries in palette order (group order, then label).

    The deliver email channel is only offered when SMTP is
    configured: without it the channel can be picked in the inspector
    and only fails at save time, which is the bug. Entries are copied
    so filtering never mutates the shared NODE_TYPES rows.
    """
    import copy

    from app.services import email_service

    order = {group: i for i, group in enumerate(GROUP_ORDER)}
    entries = sorted(
        (copy.deepcopy(e) for e in NODE_TYPES),
        key=lambda e: (order.get(e["group"], len(GROUP_ORDER)), e["label"]),
    )
    if not email_service.email_enabled(db):
        for entry in entries:
            if entry.get("type") != "deliver":
                continue
            channel = ((entry.get("config_schema") or {}).get("properties") or {}).get("channel") or {}
            enum = channel.get("enum")
            if isinstance(enum, list) and "email" in enum:
                channel["enum"] = [c for c in enum if c != "email"]
    return entries


def is_executable(ntype: str | None) -> bool:
    """True when the type runs in the engine (Note never does)."""
    entry = get_node_type(ntype)
    return bool(entry and entry["engine_runner"] is not None)
