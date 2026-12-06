"""Real Model Context Protocol (MCP) server for AgentOS.

Exposes the platform to any MCP client (Claude Desktop, Cursor, Claude Code,
MCP Inspector…) over the **Streamable HTTP** transport (mounted at ``/mcp`` by
``app.main``) or **stdio** (``python -m app.services.mcp_server``).

Authentication for the HTTP transport is enforced by an ASGI middleware in
``app.main`` (Bearer API key, or ``MCP_ACCESS_TOKEN`` when configured). Tools
take an explicit ``workspace_id`` - list workspaces first to discover them.

Every tool is async and opens its own storage handle via make_db()
(SQLite in local mode, Firestore otherwise), so no request-scoped
state leaks between calls.
"""

from contextvars import ContextVar

from fastapi import HTTPException
from mcp.server.mcpserver import MCPServer

from app.api.workspaces import require_workspace_access
from app.core.db import make_db
from app.schemas.mcp import ChatCompletionRequest, ChatMessage
from app.schemas.memory import MemoryEntryCreate
from app.services import (
    agent_service,
    api_key_service,
    auth_service,
    custom_mcp_service,
    mcp_service,
    memory_service,
    tool_service,
    workspace_service,
)

mcp = MCPServer("agentos")

# The MCP auth middleware in app.main sets these per request from the
# verified ``agos_`` API key, so tools know which user is calling and
# which scopes the key grants. The shared MCP_ACCESS_TOKEN path has no
# user and no key, so it gets no workspace access (documented in the
# PR): only agos_ keys are scoped. Tests set the user id directly and
# leave the key record unset, which means "no key, no scope cap".
current_mcp_user_id: ContextVar[str | None] = ContextVar(
    "agentos_mcp_user_id", default=None
)
current_mcp_key_scopes: ContextVar[dict | None] = ContextVar(
    "agentos_mcp_key", default=None
)


def _current_user_id() -> str | None:
    return current_mcp_user_id.get()


def _key_scope_ok(*scopes: str) -> bool:
    """True when the caller's key grants the scopes, or no key is in play.

    Shared-token calls and direct test calls carry no key record, so
    they are not scope-checked here; the workspace check below still
    applies to them (shared-token calls have no user, so they fail it).
    """
    record = current_mcp_key_scopes.get()
    if record is None:
        return True
    return api_key_service.key_has_scope(record, *scopes)


async def _require_membership(
    db, user_id: str | None, workspace_id: str, **kwargs
) -> bool:
    """True when the caller may touch this workspace.

    Runs the one workspace access check: a member, a superuser, or the
    demo carve-out when the caller asked for it (``allow_demo_read`` /
    ``allow_demo_run``). No user id (shared-token calls) never passes.
    A 404/403 from the check is False here, matching the old behaviour
    of answering "no access" instead of raising.
    """
    if not user_id:
        return False
    # Scope first, through this server's own key record: the workspace
    # helper also checks scopes via the REST deps var (set by the same
    # middleware), but a direct tool caller only sets this one, so the
    # check has to live here too. No key record means no scope cap.
    required_scope = kwargs.get("required_scope")
    if required_scope is not None and not _key_scope_ok(required_scope):
        return False
    user = auth_service.get_user_by_id(db, user_id)
    if user is None:
        return False
    try:
        await require_workspace_access(db, user, workspace_id, **kwargs)
    except HTTPException:
        return False
    return True


def _no_access(workspace_id: str) -> dict:
    return {"ok": False, "error": f"no access to workspace '{workspace_id}'"}


# ─── Workspaces ─────────────────────────────────────


@mcp.tool()
async def list_workspaces() -> list[dict]:
    """List the caller's workspaces (id, name, slug, description).

    Only workspaces the API key owner is a member of (superusers see
    all). A shared-token call has no user, so it sees none: the old
    behavior listed every workspace to anyone with a valid key.
    """
    db = make_db()
    user_id = _current_user_id()
    if not _key_scope_ok("read"):
        return []
    rows = db.query(workspace_service.WORKSPACES)
    out = []
    for w in rows:
        if w.get("deleted_at"):
            continue
        if user_id is None:
            continue
        if not await _require_membership(db, user_id, str(w.get("id"))):
            continue
        out.append({
            "id": w.get("id"),
            "name": w.get("name"),
            "slug": w.get("slug"),
            "description": w.get("description"),
        })
    return out


# ─── Agents ─────────────────────────────────────────


@mcp.tool()
async def list_agents(workspace_id: str) -> list[dict]:
    """List agents in a workspace (id, name, model, status)."""
    db = make_db()
    if not await _require_membership(
        db, _current_user_id(), workspace_id, allow_demo_read=True, required_scope="read"
    ):
        raise ValueError(f"no access to workspace '{workspace_id}'")
    agents, _ = await agent_service.list_workspace_agents(db, workspace_id)
    return [
        {
            "id": a.get("id"),
            "name": a.get("name"),
            "description": a.get("description"),
            "model_provider": a.get("model_provider"),
            "model_name": a.get("model_name"),
            "status": a.get("status"),
        }
        for a in agents
    ]


@mcp.tool()
async def run_agent(workspace_id: str, agent_name: str, input: str) -> dict:
    """Run an agent by name with the given input and wait for its output.

    Runs synchronously in-process (may take several seconds for tool loops).
    Returns the completed execution: status, response, tokens, cost.
    """
    db = make_db()
    if not await _require_membership(
        db, _current_user_id(), workspace_id, allow_demo_run=True, required_scope="write"
    ):
        return _no_access(workspace_id)
    agents, _ = await agent_service.list_workspace_agents(db, workspace_id)
    agent = next(
        (a for a in agents if (a.get("name") or "").lower() == agent_name.lower()),
        None,
    )
    if agent is None:
        return {"ok": False, "error": f"Agent '{agent_name}' not found in workspace"}

    from app.schemas.agent import AgentExecutionCreate
    from app.services.execution_engine import run_agent_execution

    execution = await agent_service.create_execution(
        db, agent["id"], AgentExecutionCreate(input_data={"input": input})
    )
    execution = await agent_service.start_execution(db, execution)
    await run_agent_execution(db, execution["id"])

    done = await agent_service.get_execution_by_id(db, execution["id"])
    return {
        "ok": done.get("status") == "completed",
        "status": done.get("status"),
        "response": (done.get("output_data") or {}).get("response"),
        "tool_steps": (done.get("output_data") or {}).get("tool_steps"),
        "error": done.get("error_message"),
        "prompt_tokens": done.get("prompt_tokens"),
        "completion_tokens": done.get("completion_tokens"),
        "cost_usd": done.get("cost_usd"),
    }


# ─── Tools ──────────────────────────────────────────


@mcp.tool()
async def list_tools(workspace_id: str | None = None) -> list[dict]:
    """List tools: registered tools plus enabled custom MCP server tools
    (grouped by server in the name, Dify-style "Server: tool").

    A workspace id scopes the list and needs membership; without one
    only public tools are listed, as before.
    """
    db = make_db()
    if workspace_id:
        if not await _require_membership(
            db, _current_user_id(), workspace_id, allow_demo_read=True, required_scope="read"
        ):
            raise ValueError(f"no access to workspace '{workspace_id}'")
        tools, _ = await tool_service.list_workspace_tools(db, workspace_id)
        mcp_tools, _unavailable = await custom_mcp_service.list_enabled_mcp_tools(
            db, workspace_id
        )
        rows = list(tools) + list(mcp_tools)
    else:
        rows, _ = await tool_service.list_public_tools(db)
    return [
        {
            "id": t.get("id"),
            "name": t.get("name"),
            "slug": t.get("slug"),
            "description": t.get("description"),
            "tool_type": t.get("tool_type") or "mcp",
        }
        for t in rows
    ]


@mcp.tool()
async def execute_tool(workspace_id: str, tool_name: str, params: dict) -> dict:
    """Execute a registered tool (HTTP endpoint) by name with the given params.

    Destructive tools are refused here: this path has no run and no
    approver, so there is nothing to pause for. Call a destructive
    tool through an agent run instead, where the approval gate can
    ask first.
    """
    db = make_db()
    if not await _require_membership(
        db, _current_user_id(), workspace_id, required_scope="write"
    ):
        return _no_access(workspace_id)
    tools, _ = await tool_service.list_workspace_tools(db, workspace_id)
    tool = next(
        (t for t in tools if (t.get("name") or "").lower() == tool_name.lower()
         or (t.get("slug") or "") == tool_name),
        None,
    )
    if tool is None:
        # MCP synthetic rows (mcp:{server}:{name}) resolve the same way.
        mcp_tools, _unavailable = await custom_mcp_service.list_enabled_mcp_tools(
            db, workspace_id
        )
        tool = next(
            (t for t in mcp_tools if (t.get("name") or "").lower() == tool_name.lower()
             or (t.get("slug") or "") == tool_name or str(t.get("id")) == tool_name),
            None,
        )
    if tool is None:
        return {"ok": False, "error": f"Tool '{tool_name}' not found in workspace"}

    from app.services import guardrails

    needs, reason = guardrails.requires_approval(tool, None)
    if needs:
        return {
            "ok": False,
            "error": (
                f"Tool '{tool_name}' is destructive ({reason}) and needs "
                "approval. Run it through an agent instead: POST "
                ".../agents/{agent_id}/runs, then approve at "
                ".../runs/{run_id}/continue."
            ),
        }

    from app.services.execution_engine import run_tool

    result, _attempts = await run_tool(db, tool, params=params or {})
    return result


# ─── Chat ───────────────────────────────────────────


@mcp.tool()
async def chat(message: str, model: str = "gpt-4o-mini", system_prompt: str | None = None) -> dict:
    """Send a chat message through the LLM gateway (provider fallback included)."""
    db = make_db()
    if not _key_scope_ok("write"):
        return {"ok": False, "error": "API key lacks the 'write' scope"}
    messages = []
    if system_prompt:
        messages.append(ChatMessage(role="system", content=system_prompt))
    messages.append(ChatMessage(role="user", content=message))

    response = await mcp_service.route_chat_completion(
        db,
        ChatCompletionRequest(model=model, messages=messages, temperature=0.7, max_tokens=2048),
    )
    content = response.choices[0]["message"]["content"] if response.choices else ""
    return {
        "response": content,
        "model": response.model,
        "provider": response.provider.value,
        "usage": response.usage,
        "cost_usd": response.cost_usd,
    }


# ─── Memory ─────────────────────────────────────────


@mcp.tool()
async def memory_search(workspace_id: str, query: str, limit: int = 10) -> list[dict]:
    """Search a workspace's memory by keyword."""
    db = make_db()
    if not await _require_membership(
        db, _current_user_id(), workspace_id, allow_demo_read=True, required_scope="read"
    ):
        raise ValueError(f"no access to workspace '{workspace_id}'")
    return await memory_service.search_memory(
        db, query, workspace_id=workspace_id, limit=min(limit, 50)
    )


@mcp.tool()
async def memory_store(
    workspace_id: str,
    content: str,
    memory_type: str = "conversation",
    session_id: str | None = None,
) -> dict:
    """Store a memory entry in a workspace."""
    db = make_db()
    if not await _require_membership(
        db, _current_user_id(), workspace_id, required_scope="write"
    ):
        return _no_access(workspace_id)
    entry = await memory_service.create_entry(
        db,
        MemoryEntryCreate(role="user", content=content, memory_type=memory_type, session_id=session_id),
        workspace_id=workspace_id,
    )
    return {"id": entry["id"], "memory_type": memory_type}


# ─── stdio entry point (local dev / desktop clients) ──


if __name__ == "__main__":
    mcp.run()  # stdio transport
