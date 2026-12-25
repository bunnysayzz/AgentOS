"""Connector routes: catalog, connect, disconnect, test, actions.

Workspace membership follows the other workspace surfaces:
catalog is member-readable and, like agents/tools, guest-readable
on the public demo workspace (the page shows guests the catalog
with a sign-in link instead of a connect button; the catalog never
carries credentials). Connecting/disconnecting (credential
handling) is Admin+, testing and running an action is Member+;
guests never reach those routes.
"""

from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import PlainTextResponse, RedirectResponse

from app.api.deps import get_current_active_user, require_superuser
from app.core.config import settings
from app.api.workspaces import workspace_access
from app.core.database import get_db
from app.core.db import AnyDB
from app.core.enums import MembershipRole
from app.core.rows import UserRow, WorkspaceRow
from app.schemas.connector import (
    ActionRequest,
    ActionResponse,
    ConnectRequest,
    OAuthAppRequest,
    ConnectionResponse,
    TestResponse,
)
from app.services import connector_approval_service, connector_oauth_service, connector_service
from app.services.connectors.sdk import ConnectorError

router = APIRouter(
    prefix="/workspaces/{workspace_id}/connectors",
    tags=["Connectors"],
)

# Host-level OAuth app + the single provider callback. The callback
# is top-level because every provider registers exactly one redirect
# URI; the state row binds it back to workspace + member.
oauth_router = APIRouter(prefix="/connectors", tags=["Connectors"])


def _public_base(request: Request) -> str:
    if settings.AGENTOS_PUBLIC_URL:
        return settings.AGENTOS_PUBLIC_URL.rstrip("/")
    return str(request.base_url).rstrip("/")


def _raise(exc: ConnectorError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.message)


@router.get("")
@router.get("/")
async def list_connectors(
    request: Request,
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    db: AnyDB = Depends(get_db),
):
    """Connector catalog with this workspace's connections.

    Guests may read it on the public demo workspace only; a
    signed-in caller gets 404 there, same as the other demo reads.
    """
    return connector_service.catalog(db, str(workspace.id), _public_base(request))


@router.post(
    "/{connector_id}/connect",
    response_model=ConnectionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def connect_connector(
    connector_id: str,
    body: ConnectRequest,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.ADMIN)
    ),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Connect a connector (Admin+). Credentials are encrypted at
    rest and never returned; one agent tool per action is created."""
    try:
        connection = await connector_service.connect(
            db,
            str(workspace.id),
            connector_id,
            body.credentials,
            name=body.name,
            user_id=str(current_user.id),
        )
    except ConnectorError as exc:
        raise _raise(exc) from None
    return ConnectionResponse(**connection)


@router.delete("/connections/{connection_id}")
async def disconnect_connector(
    connection_id: str,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Disconnect: your own one-click connection as Member+, anyone
    else's (and BYOK) as Admin+. Removes tools, wipes credentials,
    best-effort revokes the OAuth grant."""
    from app.services import workspace_service

    membership = await workspace_service.get_workspace_membership(
        db, str(current_user.id), str(workspace.id)
    )
    is_admin = bool(current_user.get("is_superuser")) or (
        (membership or {}).get("role") in ("admin", "owner")
    )
    try:
        return await connector_service.disconnect(
            db, str(workspace.id), connection_id,
            user_id=str(current_user.id), is_admin=is_admin,
        )
    except ConnectorError as exc:
        raise _raise(exc) from None


@router.post("/{connector_id}/oauth/start")
async def start_oauth(
    connector_id: str,
    request: Request,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """One-click start (Member+): provider authorize URL for the
    member's own account. 409 plainly when the host app is not set
    up, naming what an admin sets. No secret in the response."""
    try:
        return connector_oauth_service.start_flow(
            db, str(workspace.id), connector_id,
            str(current_user.id), _public_base(request),
        )
    except ConnectorError as exc:
        raise _raise(exc) from None


@router.post("/connections/{connection_id}/test", response_model=TestResponse)
async def test_connection(
    connection_id: str,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    db: AnyDB = Depends(get_db),
):
    """Probe the connection with its stored credentials (Member+)."""
    try:
        return await connector_service.test_connection(
            db, str(workspace.id), connection_id
        )
    except ConnectorError as exc:
        raise _raise(exc) from None


@router.post(
    "/connections/{connection_id}/actions/{action_name}",
    response_model=ActionResponse,
)
async def run_action(
    connection_id: str,
    action_name: str,
    body: ActionRequest,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Run one connector action (Member+).

    A write action changes things outside AgentOS, so running one
    directly is Admin+ (or superuser). ``approved=true`` in the same
    request is not approval, it is the requester approving
    themselves, and it no longer opens the gate for members.
    Members run writes through an agent run instead, where the run
    parks and a different member approves it (solo-workspace
    fallback aside, see approval_service). Upstream failures come
    back as {ok: false, result: {error}} with HTTP 200; unknown
    connection/action and bad params are HTTP errors.
    """
    try:
        is_write = connector_service.action_is_write(
            db, str(workspace.id), connection_id, action_name
        )
        if is_write:
            from app.services import audit_service, workspace_service

            membership = await workspace_service.get_workspace_membership(
                db, str(current_user.id), str(workspace.id)
            )
            role = (membership or {}).get("role")
            if not current_user.get("is_superuser") and role not in ("admin", "owner"):
                audit_service.record_security_event(
                    db, "approval.self_approve_blocked",
                    user_id=str(current_user.id), workspace_id=str(workspace.id),
                    resource_type="connector_action",
                    resource_id=f"{connection_id}:{action_name}",
                    details={"surface": "connector_direct"},
                )
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=(
                        "This connector action writes outside AgentOS. "
                        "A workspace admin or owner runs it directly, "
                        "or run it through an agent so another member "
                        "can approve it. Confirming your own request "
                        "is not approval."
                    ),
                )
        result = await connector_service.run_action(
            db, str(workspace.id), connection_id, action_name, body.params
        )
        if is_write:
            from app.services import audit_service

            audit_service.record_security_event(
                db, "approval.connector_write_run",
                user_id=str(current_user.id), workspace_id=str(workspace.id),
                resource_type="connector_action",
                resource_id=f"{connection_id}:{action_name}",
                details={"ok": bool(result.get("ok"))},
            )
        return result
    except ConnectorError as exc:
        raise _raise(exc) from None


# ─── Write approvals (GraphQL-invoked writes park here) ─────

@router.get("/approvals")
async def list_connector_approvals(
    status_filter: str | None = None,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    db: AnyDB = Depends(get_db),
):
    """Pending/decided connector write requests (Member+)."""
    return {
        "approvals": connector_approval_service.list_approvals(
            db, str(workspace.id), status=status_filter
        )
    }


@router.post("/approvals/{approval_id}/approve")
async def approve_connector_write(
    approval_id: str,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    current_user: UserRow = Depends(get_current_active_user),
    db: AnyDB = Depends(get_db),
):
    """Approve and run the exact bound write once (Member+).

    Four-eyes: the requester cannot approve their own request when
    another eligible approver exists (solo fallback is audited).
    """
    try:
        return await connector_approval_service.decide(
            db, str(workspace.id), approval_id,
            approve=True, user_id=str(current_user.id),
        )
    except ConnectorError as exc:
        raise _raise(exc) from None


@router.post("/approvals/{approval_id}/reject")
async def reject_connector_write(
    approval_id: str,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    current_user: UserRow = Depends(get_current_active_user),
    db: AnyDB = Depends(get_db),
):
    """Reject a pending connector write; nothing runs (Member+)."""
    try:
        return await connector_approval_service.decide(
            db, str(workspace.id), approval_id,
            approve=False, user_id=str(current_user.id),
        )
    except ConnectorError as exc:
        raise _raise(exc) from None


# ─── Host OAuth apps (superuser) + provider callback ───────────────

@oauth_router.get("/oauth/apps")
async def list_oauth_apps(
    request: Request,
    _admin: UserRow = Depends(require_superuser),
    db: AnyDB = Depends(get_db),
):
    """Host app status per provider. Configured/source/hint only."""
    return {
        "apps": [
            {"connector_id": cid,
             **connector_oauth_service.public_status(db, cid, _public_base(request))}
            for cid in connector_oauth_service.PROVIDERS
        ]
    }


@oauth_router.put("/oauth/apps/{connector_id}")
async def set_oauth_app(
    connector_id: str,
    body: OAuthAppRequest,
    request: Request,
    admin: UserRow = Depends(require_superuser),
    db: AnyDB = Depends(get_db),
):
    """Set the host OAuth app once (superuser). Stored encrypted,
    never returned. Env-configured providers refuse (env wins)."""
    try:
        status_out = connector_oauth_service.set_app(
            db, connector_id, body.client_id, body.client_secret,
            user_id=str(admin.id),
        )
    except ConnectorError as exc:
        raise _raise(exc) from None
    return {"connector_id": connector_id, **status_out,
            "redirect_uri": connector_oauth_service.redirect_uri(_public_base(request))}


@oauth_router.delete("/oauth/apps/{connector_id}")
async def delete_oauth_app(
    connector_id: str,
    _admin: UserRow = Depends(require_superuser),
    db: AnyDB = Depends(get_db),
):
    try:
        status_out = connector_oauth_service.delete_app(db, connector_id)
    except ConnectorError as exc:
        raise _raise(exc) from None
    return {"connector_id": connector_id, **status_out}


@oauth_router.get("/oauth/callback")
async def oauth_callback(
    request: Request,
    code: str = "",
    state: str = "",
    error: str = "",
    db: AnyDB = Depends(get_db),
):
    """Provider redirect target. State is single-use and bound to
    workspace + member; the code trades server-side and the browser
    lands back on Connectors with only a status flag, never a token."""
    base = _public_base(request)
    try:
        state_row = connector_oauth_service.pop_state(db, state)
        if error:
            raise ConnectorError(
                "Connection cancelled at the provider. Nothing was connected.",
                status_code=400,
            )
        exchanged = await connector_oauth_service.exchange_code(db, state_row, code)
        await connector_service.connect(
            db,
            exchanged["workspace_id"],
            exchanged["connector_id"],
            exchanged["credentials"],
            user_id=exchanged["user_id"],
            auth_method="oauth",
            account_label=exchanged["account_label"],
            scopes=exchanged["scopes"],
            token_expires_at=exchanged["token_expires_at"],
        )
    except ConnectorError as exc:
        return RedirectResponse(
            f"{base}/connectors?oauth_error={quote(exc.message)}",
            status_code=302,
        )
    return RedirectResponse(
        f"{base}/connectors?connected={quote(exchanged['connector_id'])}",
        status_code=302,
    )


# ─── WhatsApp webhook (Meta calls this, no session) ────────────────
# Signature verification is the auth. The handler acks fast after
# dedupe + queue; it never runs agent work inline.

@oauth_router.get("/whatsapp/webhook/{connection_id}")
async def whatsapp_webhook_verify(
    connection_id: str,
    request: Request,
    db: AnyDB = Depends(get_db),
):
    from app.services import whatsapp_service

    params = request.query_params
    try:
        challenge = whatsapp_service.verify_challenge(
            db, connection_id,
            params.get("hub.mode") or "",
            params.get("hub.verify_token") or "",
            params.get("hub.challenge") or "",
        )
    except whatsapp_service.WhatsAppError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)
    return PlainTextResponse(challenge)


@oauth_router.post("/whatsapp/webhook/{connection_id}")
async def whatsapp_webhook_receive(
    connection_id: str,
    request: Request,
    db: AnyDB = Depends(get_db),
):
    from app.services import whatsapp_service

    raw = await request.body()
    try:
        return whatsapp_service.receive_webhook(
            db, connection_id, raw,
            request.headers.get("x-hub-signature-256"),
        )
    except whatsapp_service.WhatsAppError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)


@router.get("/whatsapp/events")
async def whatsapp_events(
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    """Queued WhatsApp webhook events for this workspace (Member+)."""
    from app.services import whatsapp_service

    return {"events": whatsapp_service.list_events(db, str(workspace.id))}
