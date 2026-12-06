"""One tool resolver for chat, workflow nodes, and MCP (T4, G13 B3/B4).

Before this module, tool resolution was re-implemented per caller and
the three copies disagreed:

- ``agent_runtime.load_agent_tools`` resolved agent ``tool_ids`` through
  ``tool_service.get_tool_by_id`` and appended enabled MCP tools.
- ``execution_engine._resolve_tool`` / ``_resolve_tool_by_name`` did
  id-first then name fallback across stored tools and MCP tools.
- ``mcp_server.execute_tool`` matched stored tools by name/slug, then
  MCP tools by name/slug/id.
- The REST and GraphQL test-execute endpoints had the same two-step
  lookup a fourth time.

The same tool name therefore resolved differently in chat, in a
workflow node, and over MCP: a renamed tool kept working in chat (id
binding) while failing in workflows and MCP (name lookup), and a
deleted tool was silently skipped in chat while failing elsewhere.
Every caller now goes through :func:`resolve_tool` below, so one ref
resolves to the same tool, or to nothing, everywhere. Callers keep
their own error surface (the engine raises, MCP answers with an
error dict, the runtime skips), but the resolution behind them is one
function.

MCP tools are registry rows by view, not by copy: the enabled-server
listing from ``custom_mcp_service`` is the source of truth (with its
15-minute snapshot refresh), and :func:`list_registry_tools` returns
stored tools plus that listing as one list. Persisting MCP tools as
stored ``tools`` rows would need a sync protocol (server add/remove,
rename, snapshot refresh, slug collisions with registered tools) and
a second copy that can drift; the view keeps one source of truth.
Synthetic MCP ids (``mcp:{server}:{name}``) stay the stable identity
for MCP tools, and they resolve through this module like any id.
"""

from app.core.db import FirestoreDB
from app.services import custom_mcp_service, tool_service


def _in_scope(tool: dict, workspace_id: str) -> bool:
    """True when a stored tool belongs to the workspace or is public."""
    return str(tool.get("workspace_id") or "") == str(workspace_id) or bool(
        tool.get("is_public")
    )


def _usable(tool: dict) -> bool:
    """True when a stored tool is active, not deleted, and a valid row."""
    return (
        bool(tool.get("is_active"))
        and not tool.get("deleted_at")
        and tool_service.is_valid_tool_row(tool)
    )


def _matches(tool: dict, ref: str) -> bool:
    """Match a tool by id, slug, or name, case-insensitive."""
    wanted = str(ref).lower()
    return (
        str(tool.get("id") or "").lower() == wanted
        or (tool.get("slug") or "").lower() == wanted
        or (tool.get("name") or "").lower() == wanted
    )


async def list_registry_tools(
    db: FirestoreDB, workspace_id: str
) -> tuple[list[dict], list[dict]]:
    """The registry view for one workspace: stored tools plus enabled
    custom MCP server tools, in one list.

    Returns ``(tools, unavailable)``: stored tools available to the
    workspace (workspace tools + public tools, active, not deleted)
    followed by the enabled MCP tools, and the servers whose listing
    failed, as :func:`custom_mcp_service.list_enabled_mcp_tools`
    reports them. A dead server never raises here; its tools are
    simply absent and it lands in ``unavailable``.
    """
    stored, _total = await tool_service.list_workspace_tools(db, workspace_id)
    mcp_tools, unavailable = await custom_mcp_service.list_enabled_mcp_tools(
        db, workspace_id
    )
    return list(stored) + list(mcp_tools), unavailable


async def resolve_tool(
    db: FirestoreDB,
    workspace_id: str,
    ref: str,
    *,
    mcp_tools: list[dict] | None = None,
) -> dict | None:
    """Resolve one tool ref to its row, or None when nothing matches.

    ``ref`` is a tool id (a stored UUID or a synthetic
    ``mcp:{server}:{name}``), a slug, or a name. Lookup order is fixed,
    so every caller gets the same answer for the same ref:

    1. Stored tool by id, in this workspace or public, active, not
       deleted. A stored id from another workspace never resolves.
    2. Enabled MCP tool by synthetic id.
    3. Stored tool by slug, then by name (case-insensitive).
    4. Enabled MCP tool by slug (the raw tool name) or display name.

    A renamed tool still resolves by id and stops resolving by its old
    name; a deleted or disabled tool resolves nowhere. The function
    never raises for a missing tool; callers own the error surface.

    ``mcp_tools`` is a performance cache: pass the MCP listing from
    :func:`list_registry_tools` when resolving several refs in one run,
    so the MCP servers are listed once instead of once per ref. Same
    results either way.
    """
    ref = str(ref or "")
    if not ref:
        return None

    if not ref.startswith("mcp:"):
        tool = await tool_service.get_tool_by_id(db, ref)
        if tool is not None and _in_scope(tool, workspace_id) and _usable(tool):
            return tool

    if mcp_tools is None:
        mcp_tools, _unavailable = await custom_mcp_service.list_enabled_mcp_tools(
            db, workspace_id
        )
    hit = next((t for t in mcp_tools if str(t.get("id")) == ref), None)
    if hit is not None:
        return hit

    stored, _total = await tool_service.list_workspace_tools(
        db, workspace_id, page_size=1000
    )
    hit = next((t for t in stored if (t.get("slug") or "").lower() == ref.lower()), None)
    if hit is not None:
        return hit
    hit = next((t for t in stored if (t.get("name") or "").lower() == ref.lower()), None)
    if hit is not None:
        return hit
    hit = next((t for t in mcp_tools if _matches(t, ref)), None)
    if hit is not None:
        return hit
    return None
