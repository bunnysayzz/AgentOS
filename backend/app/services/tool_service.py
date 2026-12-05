"""Tool Registry service - tool CRUD, execution tracking (Firestore-backed)."""

import uuid

from pydantic import ValidationError

from app.core.db import FirestoreDB, now_iso, stamp
from app.schemas.tool import ToolCreate, ToolResponse, ToolUpdate

TOOLS = "tools"
TOOL_EXECUTIONS = "tool_executions"


def is_valid_tool_row(row: dict) -> bool:
    """True when a stored tool row passes ToolResponse validation.

    The list endpoints skip rows that fail validation (a legacy doc with a
    non-UUID id or missing fields, left behind by the seed before the
    repair script existed), so the counts must skip the same rows or the
    dashboard says 6 while the Tools page lists 5. Same check as the API
    layer's _safe_tool_responses, minus the logging.
    """
    try:
        ToolResponse.model_validate(row)
        return True
    except ValidationError:
        return False


# ─── Errors ──────────────────────────────────────────


class ToolError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        self.message = message
        self.status_code = status_code
        super().__init__(self.message)


class ToolNotFoundError(ToolError):
    def __init__(self):
        super().__init__("Tool not found", status_code=404)


class ToolSlugTakenError(ToolError):
    def __init__(self):
        super().__init__("A tool with this slug already exists", status_code=409)


def _duration_ms(started_iso: str | None) -> int | None:
    if not started_iso:
        return None
    from datetime import datetime, timezone
    try:
        start = datetime.fromisoformat(started_iso.replace("Z", "+00:00"))
        return int((datetime.now(timezone.utc) - start).total_seconds() * 1000)
    except Exception:
        return None


# ─── Tool CRUD ──────────────────────────────────────


async def create_tool(
    db: FirestoreDB, tool_in: ToolCreate, workspace_id: str | None = None
) -> dict:
    """Create a new tool.

    The argument schema is validated here, at registration, not at call
    time: a bad schema is refused with a clear error instead of failing
    mid-run when the model tries to call the tool.
    """
    from app.services.agent_runtime import validate_tool_schema

    schema_problems = validate_tool_schema({"schema_definition": tool_in.schema_definition})
    if schema_problems:
        raise ToolError("Invalid tool schema: " + "; ".join(schema_problems))
    slug = tool_in.slug
    if slug is None:
        slug = tool_in.name.lower().replace(" ", "-").replace("_", "-")
        slug = "".join(c for c in slug if c.isalnum() or c == "-")
        if not slug:
            slug = "tool"

    for row in db.query(TOOLS, "slug", slug):
        if row.get("deleted_at"):
            continue
        # Slug uniqueness is scoped per workspace, not global: the same
        # slug may exist in two workspaces, but it stays unique within
        # one workspace and against public slugs (a public tool is
        # visible everywhere, so its slug is reserved globally, and a
        # new public tool may not shadow any existing slug).
        same_workspace = str(row.get("workspace_id") or "") == str(workspace_id or "")
        if same_workspace or row.get("is_public") or tool_in.is_public:
            raise ToolSlugTakenError()

    tool = stamp({
        "workspace_id": str(workspace_id) if workspace_id else None,
        "name": tool_in.name,
        "slug": slug,
        "description": tool_in.description,
        "tool_type": tool_in.tool_type.value,
        "source": tool_in.source,
        "schema_definition": tool_in.schema_definition,
        "parameters": tool_in.parameters,
        "retry_config": tool_in.retry_config,
        "auth_type": tool_in.auth_type.value,
        "auth_config": tool_in.auth_config,
        "is_public": tool_in.is_public,
        "is_active": True,
        "version": 1,
        "tags": tool_in.tags,
    })
    db.add(TOOLS, tool)
    return tool


async def get_tool_by_id(db: FirestoreDB, tool_id: str) -> dict | None:
    """Get a tool by ID."""
    tool = db.get(TOOLS, str(tool_id))
    if tool is None or tool.get("deleted_at"):
        return None
    return tool


async def get_tool_by_slug(db: FirestoreDB, slug: str) -> dict | None:
    """Get a tool by slug."""
    for row in db.query(TOOLS, "slug", slug):
        if not row.get("deleted_at"):
            return row
    return None


async def list_workspace_tools(
    db: FirestoreDB, workspace_id: str, page: int = 1, page_size: int = 50,
    include_inactive: bool = False,
) -> tuple[list[dict], int]:
    """List tools available to a workspace (workspace tools + public tools).

    Rows that fail ToolResponse validation are dropped here, not just in
    the API layer: the returned total is the count of rows the caller
    actually gets, and the MCP server never sees a row it cannot use.
    ``include_inactive`` is for the Tools page "Show disabled" toggle:
    a disabled tool is hidden from agents and from the default list,
    but the operator still needs a way back to re-enable it.
    """
    rows = [
        r for r in db.query(TOOLS)
        if (include_inactive or r.get("is_active")) and not r.get("deleted_at")
        and (str(r.get("workspace_id") or "") == str(workspace_id) or r.get("is_public"))
        and is_valid_tool_row(r)
    ]
    rows.sort(key=lambda r: (r.get("tool_type") or "", r.get("name") or ""))
    total = len(rows)
    start = (page - 1) * page_size
    return rows[start : start + page_size], total


async def count_workspace_tools(db: FirestoreDB, workspace_id: str) -> int:
    """Count tools available to a workspace (workspace tools + public tools).

    Same predicate as :func:`list_workspace_tools`, including the
    validation filter - the dashboard and demo-summary counts must agree
    with what the Tools page lists. A legacy invalid doc used to be
    counted here but dropped from the list, so the demo summary said 6
    tools while the page listed 5, and a signed-in dashboard said 3
    while the page listed 2 (the same one invalid public row, counted in
    every workspace and listed in none).
    """
    return len([
        r for r in db.query(TOOLS)
        if r.get("is_active") and not r.get("deleted_at")
        and (str(r.get("workspace_id") or "") == str(workspace_id) or r.get("is_public"))
        and is_valid_tool_row(r)
    ])


async def list_public_tools(
    db: FirestoreDB, page: int = 1, page_size: int = 50
) -> tuple[list[dict], int]:
    """List all public/builtin tools."""
    rows = [
        r for r in db.query(TOOLS)
        if r.get("is_public") and r.get("is_active") and not r.get("deleted_at")
        and is_valid_tool_row(r)
    ]
    rows.sort(key=lambda r: r.get("name") or "")
    total = len(rows)
    start = (page - 1) * page_size
    return rows[start : start + page_size], total


async def update_tool(db: FirestoreDB, tool: dict, tool_in: ToolUpdate) -> dict:
    """Update a tool."""
    update_data = tool_in.model_dump(exclude_unset=True)

    if "schema_definition" in update_data:
        from app.services.agent_runtime import validate_tool_schema

        schema_problems = validate_tool_schema({"schema_definition": update_data["schema_definition"]})
        if schema_problems:
            raise ToolError("Invalid tool schema: " + "; ".join(schema_problems))

    config_fields = {"schema_definition", "parameters", "auth_config", "retry_config"}
    if config_fields & set(update_data.keys()):
        tool["version"] = (tool.get("version") or 1) + 1

    for field, value in update_data.items():
        if field == "auth_type" and value is not None:
            value = value.value if hasattr(value, "value") else value
        tool[field] = value

    db.set(TOOLS, tool["id"], tool)
    return tool


async def delete_tool(db: FirestoreDB, tool: dict) -> None:
    """Soft-delete a tool."""
    tool["deleted_at"] = now_iso()
    tool["is_active"] = False
    db.set(TOOLS, tool["id"], tool)


# ─── Legacy row repair ──────────────────────────────────────────────
# The live Firestore holds at least one public tool written before the
# response schema was strict: a non-UUID id and missing source, version
# and updated_at. That row 500d /tools/public for everyone until the list
# endpoints learned to skip bad rows. This repair fixes the stored doc
# itself so the skip is a safety net, not the normal path. Run it with
# scripts/repair_public_tools.py (dry run by default).


def _is_uuid(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        uuid.UUID(value)
        return True
    except ValueError:
        return False


def repair_tool_row(row: dict) -> tuple[dict | None, list[str]]:
    """Return a ToolResponse-valid copy of a legacy tool row.

    Returns (fixed_row, fixes). Returns (None, fixes) when the row cannot
    be repaired (no usable name); the caller should deactivate such rows
    instead of deleting them, so nothing is lost silently.
    """
    fixed = dict(row)
    fixes: list[str] = []

    if not fixed.get("name"):
        return None, ["missing name, cannot repair"]

    if not _is_uuid(fixed.get("id")):
        fixed["id"] = str(uuid.uuid4())
        fixes.append("id was not a UUID, assigned a new one")
    if fixed.get("workspace_id") is not None and not _is_uuid(fixed.get("workspace_id")):
        fixed["workspace_id"] = None
        fixes.append("workspace_id was not a UUID, cleared to global")
    if not fixed.get("source"):
        fixed["source"] = "builtin"
        fixes.append("source missing, set to builtin")
    if not isinstance(fixed.get("version"), int):
        fixed["version"] = 1
        fixes.append("version missing, set to 1")
    if fixed.get("is_active") is None:
        fixed["is_active"] = True
        fixes.append("is_active missing, set to true")
    if not fixed.get("created_at"):
        fixed["created_at"] = now_iso()
        fixes.append("created_at missing, set to now")
    if not fixed.get("updated_at"):
        fixed["updated_at"] = fixed["created_at"]
        fixes.append("updated_at missing, set to created_at")
    if fixed.get("tool_type") not in ("builtin", "custom", "mcp", "webhook", "http"):
        fixed["tool_type"] = "custom"
        fixes.append("tool_type invalid, set to custom")
    if fixed.get("auth_type") not in ("none", "api_key", "oauth2", "bearer"):
        fixed["auth_type"] = "none"
        fixes.append("auth_type invalid, set to none")

    return fixed, fixes


def repair_public_tool_rows(db: FirestoreDB, dry_run: bool = True) -> dict:
    """Scan public tools, repair rows that fail ToolResponse validation.

    With dry_run True (default) nothing is written. Returns a report with
    counts and per-row fixes, so the operator sees exactly what changed.
    """
    report: dict = {"checked": 0, "valid": 0, "repaired": 0, "deactivated": 0, "rows": []}
    for row in db.query(TOOLS):
        if not row.get("is_public") or row.get("deleted_at"):
            continue
        report["checked"] += 1
        try:
            ToolResponse.model_validate(row)
            report["valid"] += 1
            continue
        except Exception:
            pass
        fixed, fixes = repair_tool_row(row)
        entry = {"slug": row.get("slug"), "old_id": row.get("id"), "fixes": fixes}
        if fixed is None:
            entry["action"] = "deactivated"
            if not dry_run:
                row["is_active"] = False
                row["deleted_at"] = now_iso()
                db.set(TOOLS, row["id"], row)
            report["deactivated"] += 1
        else:
            entry["action"] = "repaired"
            entry["new_id"] = fixed["id"]
            if not dry_run:
                if fixed["id"] != row.get("id"):
                    db.delete(TOOLS, str(row.get("id")))
                db.set(TOOLS, fixed["id"], fixed)
            report["repaired"] += 1
        report["rows"].append(entry)
    return report


# ─── Tool Execution ─────────────────────────────────


async def create_tool_execution(
    db: FirestoreDB,
    tool_id: str,
    input_params: dict | None = None,
    execution_id: str | None = None,
) -> dict:
    """Create a new tool execution record."""
    tool_exec = stamp({
        "tool_id": str(tool_id),
        "execution_id": str(execution_id) if execution_id else None,
        "status": "pending",
        "input_params": input_params,
        "output_data": None,
        "error_message": None,
        "duration_ms": None,
        "started_at": None,
        "completed_at": None,
    })
    db.add(TOOL_EXECUTIONS, tool_exec)
    return tool_exec


async def complete_tool_execution(
    db: FirestoreDB,
    tool_exec: dict,
    output_data: dict | None = None,
) -> dict:
    """Mark a tool execution as successful."""
    tool_exec["status"] = "success"
    tool_exec["output_data"] = output_data
    tool_exec["completed_at"] = now_iso()
    if tool_exec.get("started_at"):
        tool_exec["duration_ms"] = _duration_ms(tool_exec["started_at"])
    else:
        tool_exec["started_at"] = tool_exec["completed_at"]
        tool_exec["duration_ms"] = 0
    db.set(TOOL_EXECUTIONS, tool_exec["id"], tool_exec)
    return tool_exec


async def fail_tool_execution(
    db: FirestoreDB,
    tool_exec: dict,
    error_message: str,
) -> dict:
    """Mark a tool execution as failed."""
    tool_exec["status"] = "failed"
    tool_exec["error_message"] = error_message
    tool_exec["completed_at"] = now_iso()
    if tool_exec.get("started_at"):
        tool_exec["duration_ms"] = _duration_ms(tool_exec["started_at"])
    db.set(TOOL_EXECUTIONS, tool_exec["id"], tool_exec)
    return tool_exec


async def list_tool_executions(
    db: FirestoreDB, tool_id: str, page: int = 1, page_size: int = 50
) -> tuple[list[dict], int]:
    """List executions for a tool."""
    rows = db.query(TOOL_EXECUTIONS, "tool_id", str(tool_id))
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    total = len(rows)
    start = (page - 1) * page_size
    return rows[start : start + page_size], total
