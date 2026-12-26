"""Tool Registry API routes."""

import logging
import time
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import ValidationError

from app.api.deps import (
    get_current_active_user,
    get_current_user_or_guest,
    require_superuser,
)
from app.api.workspaces import require_workspace_access, workspace_access
from app.core.database import get_db
from app.core.db import AnyDB, new_id
from app.core.enums import MembershipRole
from app.core.rows import UserRow, WorkspaceRow
from app.schemas.tool import (
    MCPToolSummary,
    ToolCreate,
    ToolExecuteRequest,
    ToolExecuteResponse,
    ToolExecutionResponse,
    ToolResponse,
    ToolUpdate,
)
from app.services import (
    agent_runtime,
    builtin_tools,
    circuit_breaker,
    custom_mcp_service,
    guardrails,
    tool_registry,
    tool_service,
)

router = APIRouter(tags=["Tools"], redirect_slashes=False)

logger = logging.getLogger(__name__)


def _safe_tool_responses(tools: list[dict]) -> list[ToolResponse]:
    """Validate tool rows one by one, skipping legacy rows that fail.

    One bad Firestore doc used to 500 the whole list: the seeded public
    tool had a non-UUID id and missing source/version/updated_at, so
    ToolResponse validation raised and /tools/public returned 500 for
    everyone. Skip the bad row and log it instead; the repair script in
    scripts/repair_public_tools.py fixes the stored doc.
    """
    out: list[ToolResponse] = []
    for tool in tools:
        try:
            out.append(ToolResponse.model_validate(tool))
        except ValidationError as exc:
            logger.warning(
                "Skipping tool row that fails validation: id=%s slug=%s errors=%s",
                tool.get("id"),
                tool.get("slug"),
                exc.errors(),
            )
    return out


# ─── Dependency ─────────────────────────────────────


async def get_tool_or_404(
    tool_id: UUID,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_user_or_guest),
) -> dict:
    """Get a tool and verify the user has access.

    Guests can read public tools and tools in the demo workspace; anything
    else needs a workspace membership, as before.
    """
    from app.api.deps import is_guest_user
    from app.services import demo_service

    tool = await tool_service.get_tool_by_id(db, tool_id)
    if tool is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tool not found")

    # The public demo workspace is guest-only: a signed-in caller gets
    # 404, as if the tool did not exist, on any path. Public tools (no
    # workspace) stay readable by everyone, so this check only fires
    # for workspace-scoped demo tools. Guests read them; anything else
    # needs a workspace membership, as before.
    if tool.workspace_id:
        demo = await demo_service.get_demo_workspace(db)
        if demo is not None and str(tool.workspace_id) == str(demo["id"]):
            if is_guest_user(current_user):
                return tool
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tool not found")

    # Allow access if: public tool, same workspace, or superuser
    if tool.is_public or current_user.get("is_superuser"):
        return tool

    if is_guest_user(current_user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")

    if tool.workspace_id:
        # Check workspace membership
        from app.services import workspace_service
        membership = await workspace_service.get_workspace_membership(
            db, current_user["id"], tool.workspace_id
        )
        if membership is None:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")

    return tool


async def get_tool_for_read(
    tool_id: UUID,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_user_or_guest),
) -> dict:
    """Get a tool for a read-only endpoint.

    Same as :func:`get_tool_or_404`, except the read path used to let
    the public demo workspace be read by everyone, signed-in or not.
    The demo is guest-only now: guests read it, a signed-in caller
    gets 404, as if the tool did not exist. Mutations keep using
    :func:`get_tool_or_404` (via ``require_tool_edit_permission``),
    which still requires a real membership.
    """
    from app.api.deps import is_guest_user
    from app.services import demo_service

    tool = await tool_service.get_tool_by_id(db, tool_id)
    if tool is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tool not found")

    # The public demo workspace is guest-only: a signed-in caller gets
    # 404, as if the tool did not exist. Public tools (no workspace)
    # stay readable by everyone, so this check only fires for
    # workspace-scoped demo tools.
    if tool.workspace_id:
        demo = await demo_service.get_demo_workspace(db)
        if demo is not None and str(tool.workspace_id) == str(demo["id"]):
            if is_guest_user(current_user):
                return tool
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tool not found")

    if tool.is_public or current_user.get("is_superuser"):
        return tool

    return await _check_tool_access(db, tool, current_user)


async def _check_tool_access(db, tool, current_user) -> dict:
    """Membership check shared by the read and mutation dependencies."""
    from app.api.deps import is_guest_user

    if is_guest_user(current_user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")

    if tool.workspace_id and not current_user.get("is_superuser"):
        from app.services import workspace_service
        membership = await workspace_service.get_workspace_membership(
            db, current_user["id"], tool.workspace_id
        )
        if membership is None:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")

    return tool


# ─── Workspace Tools ────────────────────────────────


@router.get(
    "/workspaces/{workspace_id}/tools",
    response_model=list[ToolResponse],
)
@router.get(
    "/workspaces/{workspace_id}/tools/",
    response_model=list[ToolResponse],
)
async def list_tools(
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=100),
    include_inactive: bool = Query(False),
    db: AnyDB = Depends(get_db),
):
    """List tools available in a workspace (own + public)."""
    tools, total = await tool_service.list_workspace_tools(
        db, workspace.id, page=page, page_size=page_size,
        include_inactive=include_inactive,
    )
    responses = _safe_tool_responses(tools)
    for response in responses:
        response.circuit_breaker = circuit_breaker.breaker_state(str(response.id))
    return responses


@router.get(
    "/workspaces/{workspace_id}/mcp-tools",
    response_model=list[MCPToolSummary],
)
async def list_mcp_tools(
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    db: AnyDB = Depends(get_db),
):
    """Tools from the workspace's enabled custom MCP servers.

    The agent tool picker and the Tools page merge these with the
    registered tools. Only servers that listed tools successfully
    appear here: a dead server's tools are skipped (they land in the
    run log as unavailable), so nothing listed here is a dead button.
    """
    servers = await custom_mcp_service.list_custom_mcp_servers(
        db, str(workspace.id), include_instance=True
    )
    server_names = {str(s.get("id")): s.get("name") or "MCP server" for s in servers}
    mcp_tools, _unavailable = await custom_mcp_service.list_enabled_mcp_tools(
        db, str(workspace.id)
    )
    return [
        MCPToolSummary(
            id=str(t.get("id")),
            slug=str(t.get("slug") or ""),
            name=str(t.get("name") or ""),
            description=str(t.get("description") or ""),
            server_id=str((t.get("parameters") or {}).get("mcp_server_id") or ""),
            server_name=server_names.get(
                str((t.get("parameters") or {}).get("mcp_server_id") or ""), "MCP server"
            ),
            schema_definition=(t.get("schema_definition") or {}).get("parameters")
            or (t.get("schema_definition") or {}),
        )
        for t in mcp_tools
    ]


@router.post(
    "/workspaces/{workspace_id}/tools/{tool_id}/execute",
    response_model=ToolExecuteResponse,
)
async def execute_tool_endpoint(
    tool_id: str,
    body: ToolExecuteRequest,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Execute one tool directly (Member+), without an agent run.

    Resolves through the one registry: a registered tool id, or an
    MCP synthetic id (``mcp:{server}:{name}``). Destructive tools are
    refused here (403): this path has no run and no approver, so they
    run through an agent instead, where the approval gate can ask
    first. A saved Python tool is the one exception (#452): the
    signed-in member clicking Execute is the approval for this test
    run, same as the python-test endpoint, so it runs through the
    sandbox service and a missing provider answers a named 503
    instead of the generic destructive 403. Arguments are validated
    against the tool schema next (400 lists the problems). The call
    goes through the tool runner's retry + circuit breaker, so the
    response carries the attempts it took.
    cost_usd is 0: tools carry no price, only model calls do.
    """
    tool = await tool_registry.resolve_tool(db, str(workspace.id), tool_id)
    if tool is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tool not found")
    if str(tool.get("tool_type") or "") == "python":
        problems = agent_runtime.validate_tool_args(tool, body.args or {})
        if problems:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid tool arguments: " + "; ".join(problems),
            )
        from app.services import audit_service, sandbox_service

        execution_id = new_id()
        started = time.monotonic()
        try:
            result = await sandbox_service.execute_python_tool(
                tool, body.args or {}, db=db
            )
        except sandbox_service.SandboxError as exc:
            # Named refusal (no provider, provider down, bad code):
            # the message says what to set up, never a bare 403.
            raise HTTPException(status_code=exc.status_code, detail=exc.message)
        audit_service.record_security_event(
            db, "python_tool.executed",
            user_id=str(current_user.id), workspace_id=str(workspace.id),
            resource_type="tool", resource_id=str(tool.get("id")),
            details={"provider": result.get("provider"),
                     "code_hash": result.get("code_hash"),
                     "ok": result.get("ok"),
                     "duration_ms": result.get("duration_ms")},
        )
        return ToolExecuteResponse(
            tool_id=str(tool.get("id")),
            ok=bool(result.get("ok")),
            result=result,
            duration_ms=int((time.monotonic() - started) * 1000),
            attempts=1,
            cost_usd=0.0,
            execution_id=execution_id,
        )
    # Same gate as the MCP direct-execute path: a destructive tool
    # has no run and no approver here, so it is refused instead of
    # run. Run it through an agent, where the approval gate can ask
    # first, or list it on the agent's approval list.
    needs, reason = guardrails.requires_approval(tool, None)
    if needs:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"Tool '{tool.get('slug') or tool.get('name')}' is destructive ({reason}) "
                "and needs approval. Run it through an agent instead: POST "
                ".../agents/{agent_id}/runs, then approve at .../runs/{run_id}/continue."
            ),
        )
    problems = agent_runtime.validate_tool_args(tool, body.args or {})
    if problems:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid tool arguments: " + "; ".join(problems),
        )
    execution_id = new_id()
    started = time.monotonic()
    from app.services.execution_engine import run_tool

    result, attempts = await run_tool(
        db, tool, params=body.args or {}, execution_id=execution_id,
        user_id=str(current_user.id), workspace_id=str(workspace.id),
    )
    return ToolExecuteResponse(
        tool_id=str(tool.get("id")),
        ok=bool(result.get("ok")),
        result=result,
        duration_ms=int((time.monotonic() - started) * 1000),
        attempts=attempts,
        cost_usd=0.0,
        execution_id=execution_id,
    )


@router.post("/workspaces/{workspace_id}/tools/design-check")
async def design_check(
    body: dict,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    """Lint an unsaved tool draft: score, issues, safety metadata.

    The tool form calls this as the author types so name,
    description, schema, approval and retry problems show before
    save, not after a failed run. Nothing is stored or executed;
    auth config in the draft is ignored, never echoed.
    """
    from app.services import function_design

    draft = {
        key: body.get(key)
        for key in (
            "id", "name", "slug", "description", "tool_type",
            "schema_definition", "parameters", "retry_config", "tags",
        )
    }
    peers, _total = await tool_service.list_workspace_tools(
        db, str(workspace.id), page_size=200
    )
    report = function_design.lint_tool_design(draft, peers=peers)
    report["schema_problems"] = agent_runtime.validate_tool_schema(draft)
    return report


@router.get("/workspaces/{workspace_id}/tools/sandbox-status")
async def sandbox_status(
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    db: AnyDB = Depends(get_db),
):
    """Sandbox provider health for Python code tools. Honest state:
    which provider auto would pick, and why the others are off."""
    from app.services import sandbox_service

    return sandbox_service.provider_status(db)


@router.post("/workspaces/{workspace_id}/tools/python-test")
async def python_test(
    body: dict,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Test unsaved Python code from the editor (Member+).

    The click is the approval for this one run, same as a workflow
    test run. Guests never reach here: workspace_access Member+ and
    an active signed-in user are both required. No provider means a
    clear 503 setup message, never an unsandboxed host run.
    """
    from app.services import audit_service, sandbox_service

    code = str(body.get("code") or "")
    try:
        result = await sandbox_service.test_python_code(
            code,
            body.get("args") if isinstance(body.get("args"), dict) else {},
            sandbox_provider=body.get("sandbox_provider"),
            network=str(body.get("network") or "off"),
            allowlist=body.get("allowlist") if isinstance(body.get("allowlist"), list) else [],
            db=db,
        )
    except sandbox_service.SandboxError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)
    audit_service.record_security_event(
        db, "python_tool.tested",
        user_id=str(current_user.id), workspace_id=str(workspace.id),
        resource_type="tool",
        details={"provider": result.get("provider"),
                 "code_hash": result.get("code_hash"),
                 "ok": result.get("ok"),
                 "duration_ms": result.get("duration_ms")},
    )
    return result


@router.get("/sandbox/credentials")
async def sandbox_credentials_status(
    _admin: UserRow = Depends(require_superuser),
    db: AnyDB = Depends(get_db),
):
    """Host sandbox setup status + guide (superuser). No secret values."""
    from app.services import sandbox_service

    return {
        "status": sandbox_service.provider_status(db),
        "credentials": [
            sandbox_service.credential_status(db, name)
            for name in sandbox_service.CREDENTIAL_FIELDS
        ],
    }


@router.put("/sandbox/credentials/{provider}")
async def sandbox_credentials_set(
    provider: str,
    body: dict,
    admin: UserRow = Depends(require_superuser),
    db: AnyDB = Depends(get_db),
):
    """One-click key paste (superuser): stored encrypted, never returned."""
    from app.services import audit_service, sandbox_service

    try:
        out = sandbox_service.set_credentials(
            db, provider, body or {}, user_id=str(admin.id))
    except sandbox_service.SandboxError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)
    audit_service.record_security_event(
        db, "sandbox.credentials_set", user_id=str(admin.id),
        resource_type="sandbox", details={"provider": provider})
    return out


@router.delete("/sandbox/credentials/{provider}")
async def sandbox_credentials_delete(
    provider: str,
    admin: UserRow = Depends(require_superuser),
    db: AnyDB = Depends(get_db),
):
    from app.services import audit_service, sandbox_service

    try:
        out = sandbox_service.delete_credentials(db, provider)
    except sandbox_service.SandboxError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)
    audit_service.record_security_event(
        db, "sandbox.credentials_deleted", user_id=str(admin.id),
        resource_type="sandbox", details={"provider": provider})
    return out


@router.post("/workspaces/{workspace_id}/tools/github-search/test-connection")
async def test_github_search_connection(
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    """Test the GitHub search connection for this workspace (Member+).

    One cheap repository search against the workspace GITHUB_TOKEN
    secret, reporting the search quota from GitHub's rate-limit
    headers. The token itself is never returned. Works without a
    token too (public search, 10/min) so the button can show that.
    """
    return await builtin_tools.test_github_connection(db, str(workspace.id))


@router.post(
    "/workspaces/{workspace_id}/tools",
    response_model=ToolResponse,
    status_code=status.HTTP_201_CREATED,
)
@router.post(
    "/workspaces/{workspace_id}/tools/",
    response_model=ToolResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_tool(
    tool_in: ToolCreate,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: AnyDB = Depends(get_db),
):
    """Create a new tool in a workspace (Admin+)."""
    try:
        tool = await tool_service.create_tool(db, tool_in, workspace_id=workspace.id, server_managed=False)
        return ToolResponse.model_validate(tool)
    except tool_service.ToolError as e:
        # Invalid schema is a 400, a taken slug a 409; both used to
        # escape as a 500 because only the slug case was caught.
        raise HTTPException(status_code=e.status_code, detail=e.message)


# ─── Global Tools (Public + Admin) ──────────────────


@router.get("/tools/public", response_model=list[ToolResponse])
async def list_public_tools(
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=100),
    db: AnyDB = Depends(get_db),
):
    """List all public/builtin tools."""
    tools, total = await tool_service.list_public_tools(db, page=page, page_size=page_size)
    return _safe_tool_responses(tools)


@router.post("/tools", response_model=ToolResponse, status_code=status.HTTP_201_CREATED)
async def create_global_tool(
    tool_in: ToolCreate,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    """Create a global/public tool (Superuser only)."""
    try:
        tool = await tool_service.create_tool(db, tool_in, workspace_id=None)
        return ToolResponse.model_validate(tool)
    except tool_service.ToolError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)


async def require_tool_edit_permission(
    tool: dict = Depends(get_tool_or_404),
    current_user: UserRow = Depends(get_current_active_user),
    db: AnyDB = Depends(get_db),
) -> dict:
    """Require admin role for workspace tools, superuser for global tools."""
    if tool.workspace_id:
        from app.services import workspace_service
        membership = await workspace_service.get_workspace_membership(
            db, current_user.id, tool.workspace_id
        )
        if not (membership and membership.role in (MembershipRole.ADMIN, MembershipRole.OWNER)):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Admin role required to modify this tool",
            )
    elif not current_user.is_superuser:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Superuser role required to modify global tools",
        )
    return tool


# ─── Single Tool Operations ─────────────────────────


@router.get("/tools/{tool_id}", response_model=ToolResponse)
async def get_tool(tool: dict = Depends(get_tool_for_read)):
    """Get a tool by ID."""
    return ToolResponse.model_validate(tool)


@router.get("/tools/{tool_id}/design")
async def get_tool_design(
    tool: dict = Depends(get_tool_for_read),
    db: AnyDB = Depends(get_db),
):
    """Function design report for one saved tool, peers included so
    confusable names are flagged against the workspace set."""
    from app.services import function_design

    peers = []
    workspace_id = tool.get("workspace_id") if isinstance(tool, dict) else getattr(tool, "workspace_id", None)
    if workspace_id:
        peers, _total = await tool_service.list_workspace_tools(
            db, str(workspace_id), page_size=200
        )
    return function_design.lint_tool_design(dict(tool), peers=peers)


@router.patch("/tools/{tool_id}", response_model=ToolResponse)
async def update_tool(
    tool_in: ToolUpdate,
    tool: dict = Depends(require_tool_edit_permission),
    db: AnyDB = Depends(get_db),
):
    """Update a tool."""
    try:
        tool = await tool_service.update_tool(db, tool, tool_in, server_managed=False)
    except tool_service.ToolError as e:
        # An invalid schema on update is a 400, not a 500.
        raise HTTPException(status_code=e.status_code, detail=e.message)
    return ToolResponse.model_validate(tool)


@router.delete("/tools/{tool_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_tool(
    tool: dict = Depends(require_tool_edit_permission),
    db: AnyDB = Depends(get_db),
):
    """Delete a tool (soft-delete)."""

    await tool_service.delete_tool(db, tool)
    return None


# ─── Tool Executions ────────────────────────────────


@router.get("/tools/{tool_id}/executions", response_model=list[ToolExecutionResponse])
async def list_tool_executions(
    tool: dict = Depends(get_tool_for_read),
    current_user: UserRow = Depends(get_current_user_or_guest),
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=100),
    db: AnyDB = Depends(get_db),
):
    """List executions for a tool."""
    executions, total = await tool_service.list_tool_executions(
        db, tool.id, page=page, page_size=page_size
    )
    from app.api.deps import is_guest_user
    from app.services import run_store

    guest = is_guest_user(current_user)
    return [
        ToolExecutionResponse.model_validate(
            run_store.redact_run_content({**e}) if guest else e
        )
        for e in executions
    ]
