"""Connector connections: encrypted credential storage + tool binding.

Storage follows the custom-MCP / secrets pattern: one document per
connection in the document store (Firestore / SQL / Mongo / SQLite
all run the same code), credentials Fernet-encrypted as one JSON blob
via ``secret_service`` (ENCRYPTION_KEY through key_provider), never
serialized back out.

On connect, one workspace Tool row is created per action so agents
can call the actions through the normal tool path (Playground,
orchestrator, workflows). The tool row carries only ids
(connector / connection / action) - never credentials. Write actions
get ``parameters.method = POST`` plus ``connector_write`` so the
existing approval gate (guardrails.requires_approval) parks them for
approval in agent runs and the direct tool-execute endpoint refuses
them. On disconnect the tools are soft-deleted and the stored
credential blob is wiped.
"""

from __future__ import annotations

import json
import logging
import time

from app.core.collections import CONNECTOR_CONNECTIONS, TOOLS
from app.core.db import AnyDB, now_iso, stamp
from app.core.enums import ToolAuthType, ToolType
from app.schemas.tool import ToolCreate
from app.services import secret_service, tool_service
from app.services.health_state import health_state
from app.services.connectors import REGISTRY
from app.services.connectors.sdk import (
    Connector,
    ConnectorContext,
    ConnectorError,
    sanitize,
    validate_params,
)

logger = logging.getLogger(__name__)


class ConnectorServiceError(ConnectorError):
    """Service-layer error carrying an HTTP status for the router."""


def _not_found(what: str = "Connection") -> ConnectorServiceError:
    return ConnectorServiceError(f"{what} not found", status_code=404)


# ─── Credential encryption ─────────────────────────────────────────


def _encrypt_credentials(credentials: dict) -> str:
    return secret_service.encrypt_value(json.dumps(credentials))


def _decrypt_credentials(row: dict) -> dict:
    blob = row.get("encrypted_credentials")
    if not blob:
        return {}
    try:
        parsed = json.loads(secret_service.decrypt_value(blob))
    except Exception:
        raise ConnectorServiceError(
            "Stored credentials could not be decrypted (encryption key "
            "changed?); disconnect and reconnect this connector.",
            status_code=500,
        ) from None
    return parsed if isinstance(parsed, dict) else {}


def _public_connection(row: dict) -> dict:
    """Connection shape safe to return: no credential material, ever."""
    return {
        "id": str(row.get("id")),
        "connector_id": row.get("connector_id"),
        "workspace_id": str(row.get("workspace_id")),
        "name": row.get("name") or row.get("connector_id"),
        "status": row.get("status") or "connected",
        "health": health_state(row.get("last_tested_at"), row.get("last_error"), row.get("status")),
        "last_tested_at": row.get("last_tested_at"),
        "last_error": row.get("last_error"),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
    }


def _validate_credentials(connector: Connector, credentials: dict) -> dict:
    """Keep only declared fields; required fields must be non-empty."""
    if not isinstance(credentials, dict):
        raise ConnectorServiceError(
            "credentials must be an object", status_code=400
        )
    declared = {f.key: f for f in connector.auth_fields}
    unknown = sorted(set(credentials) - set(declared))
    if unknown:
        raise ConnectorServiceError(
            f"Unknown credential field(s) for {connector.id}: "
            f"{', '.join(unknown)}",
            status_code=400,
        )
    cleaned: dict[str, str] = {}
    for key, field in declared.items():
        value = credentials.get(key)
        value = str(value).strip() if value is not None else ""
        if field.required and not value:
            raise ConnectorServiceError(
                f"Credential '{field.label}' is required", status_code=400
            )
        if value:
            cleaned[key] = value
    return cleaned


# ─── Catalog ───────────────────────────────────────────────────────


def list_connections(db: AnyDB, workspace_id: str) -> list[dict]:
    rows = [
        r for r in db.query(CONNECTOR_CONNECTIONS, "workspace_id", str(workspace_id))
        if not r.get("deleted_at")
    ]
    rows.sort(key=lambda r: r.get("created_at") or "")
    return rows


def catalog(db: AnyDB, workspace_id: str) -> dict:
    """The GET /connectors payload: manifests + this workspace's state."""
    by_connector: dict[str, list[dict]] = {}
    for row in list_connections(db, workspace_id):
        by_connector.setdefault(str(row.get("connector_id")), []).append(row)
    # Live action tools per connection, so deleting one action tool
    # from the Tools page shows up here instead of the page claiming
    # the full action set is still connected.
    tool_counts: dict[str, int] = {}
    for row in db.query(TOOLS, "workspace_id", str(workspace_id)):
        if row.get("deleted_at") or not row.get("is_active"):
            continue
        conn_id = str((row.get("parameters") or {}).get("connector_connection_id") or "")
        if conn_id:
            tool_counts[conn_id] = tool_counts.get(conn_id, 0) + 1
    connectors = []
    for connector in REGISTRY.all():
        entry = connector.to_dict()
        connections = [
            {
                "id": str(r.get("id")),
                "name": r.get("name") or connector.name,
                "status": r.get("status") or "connected",
                "health": health_state(r.get("last_tested_at"), r.get("last_error"), r.get("status")),
                "last_tested_at": r.get("last_tested_at"),
                "last_error": r.get("last_error"),
                "created_at": r.get("created_at"),
                "tool_count": tool_counts.get(str(r.get("id")), 0),
            }
            for r in by_connector.get(connector.id, [])
        ]
        entry["connected"] = bool(connections)
        entry["connections"] = connections
        connectors.append(entry)
    return {"connectors": connectors}


# ─── Tool binding ──────────────────────────────────────────────────


def _tool_slug(connector_id: str, action_name: str, connection_id: str) -> str:
    base = f"{connector_id}-{action_name}".replace("_", "-")
    return f"{base}-{connection_id[:8]}"


async def _create_action_tools(
    db: AnyDB, workspace_id: str, connector: Connector, connection: dict
) -> list[dict]:
    created: list[dict] = []
    try:
        for action in connector.actions:
            tool = await tool_service.create_tool(
                db,
                ToolCreate(
                    name=(
                        f"{connector.name}: {action.name} "
                        f"({connection.get('name')})"
                    )[:256],
                    slug=_tool_slug(
                        connector.id, action.name, str(connection["id"])
                    ),
                    description=action.description,
                    tool_type=ToolType.CONNECTOR,
                    schema_definition=action.params_schema,
                    parameters={
                        "connector_id": connector.id,
                        "connector_connection_id": str(connection["id"]),
                        "connector_action": action.name,
                        "connector_write": action.write,
                        # guardrails keys destructive/approval off the
                        # method; write actions park for approval.
                        "method": "POST" if action.write else "GET",
                    },
                    # A retried write can double-send (message, issue,
                    # email): write tools never auto-retry.
                    retry_config={"max_retries": 0 if action.write else 1},
                    auth_type=ToolAuthType.NONE,
                    auth_config=None,
                    is_public=False,
                    tags=["connector", connector.id],
                    source=f"connector:{connector.id}:{action.name}",
                ),
                workspace_id=str(workspace_id),
                server_managed=True,
            )
            created.append(tool)
    except Exception:
        for tool in created:
            await tool_service.delete_tool(db, tool)
        raise
    return created


async def _delete_action_tools(
    db: AnyDB, workspace_id: str, connection_id: str
) -> int:
    removed = 0
    for row in db.query(TOOLS, "workspace_id", str(workspace_id)):
        params = row.get("parameters") or {}
        if str(params.get("connector_connection_id") or "") != str(connection_id):
            continue
        if row.get("deleted_at"):
            continue
        await tool_service.delete_tool(db, row)
        removed += 1
    return removed


# ─── Connect / disconnect ──────────────────────────────────────────


async def connect(
    db: AnyDB,
    workspace_id: str,
    connector_id: str,
    credentials: dict,
    name: str | None = None,
    user_id: str | None = None,
) -> dict:
    connector = REGISTRY.get(connector_id)
    if connector is None:
        raise _not_found("Connector")
    cleaned = _validate_credentials(connector, credentials or {})
    connection = stamp({
        "workspace_id": str(workspace_id),
        "connector_id": connector.id,
        "name": (name or "").strip() or connector.name,
        "status": "connected",
        "last_tested_at": None,
        "last_error": None,
        "encrypted_credentials": _encrypt_credentials(cleaned),
        "created_by": str(user_id) if user_id else None,
        "deleted_at": None,
    })
    db.add(CONNECTOR_CONNECTIONS, connection)
    try:
        await _create_action_tools(db, workspace_id, connector, connection)
    except Exception:
        # No half-connected state: tools failed, so the connection
        # (and its credential blob) goes away too.
        db.delete(CONNECTOR_CONNECTIONS, str(connection["id"]))
        raise
    logger.info(
        "connector connected workspace=%s connector=%s connection=%s",
        workspace_id, connector.id, connection["id"],
    )
    return _public_connection(connection)


def get_connection(
    db: AnyDB, workspace_id: str, connection_id: str
) -> dict | None:
    row = db.get(CONNECTOR_CONNECTIONS, str(connection_id))
    if row is None or row.get("deleted_at"):
        return None
    if str(row.get("workspace_id") or "") != str(workspace_id):
        return None
    return row


async def disconnect(
    db: AnyDB, workspace_id: str, connection_id: str
) -> dict:
    row = get_connection(db, workspace_id, connection_id)
    if row is None:
        raise _not_found()
    await _delete_action_tools(db, workspace_id, str(connection_id))
    row["deleted_at"] = now_iso()
    row["status"] = "disconnected"
    row["encrypted_credentials"] = None  # wipe the secret, keep the audit row
    db.set(CONNECTOR_CONNECTIONS, str(row["id"]), row)
    logger.info(
        "connector disconnected workspace=%s connection=%s",
        workspace_id, connection_id,
    )
    return {"ok": True, "id": str(connection_id)}


# ─── Test + action execution ───────────────────────────────────────


def _context(db: AnyDB, workspace_id: str, connection_id: str):
    row = get_connection(db, workspace_id, connection_id)
    if row is None:
        raise _not_found()
    connector = REGISTRY.get(str(row.get("connector_id") or ""))
    if connector is None:
        raise ConnectorServiceError(
            "This connection's connector is no longer available",
            status_code=410,
        )
    ctx = ConnectorContext(
        connector_id=connector.id,
        connection_id=str(row["id"]),
        workspace_id=str(workspace_id),
        credentials=_decrypt_credentials(row),
    )
    return connector, row, ctx


async def test_connection(
    db: AnyDB, workspace_id: str, connection_id: str
) -> dict:
    connector, row, ctx = _context(db, workspace_id, connection_id)
    started = time.monotonic()
    try:
        detail = await connector.test_handler(ctx)
    except ConnectorError as exc:
        _record_test(db, row, ok=False, detail=ctx.redact(exc.message))
        return {"ok": False, "detail": ctx.redact(exc.message)}
    except Exception as exc:  # never leak a stack or a secret
        logger.warning(
            "connector test failed connection=%s error=%s",
            connection_id, exc.__class__.__name__,
        )
        _record_test(db, row, ok=False, detail=ctx.redact(f"Test failed: {exc}"))
        return {"ok": False, "detail": ctx.redact(f"Test failed: {exc}")}
    _record_test(db, row, ok=True)
    logger.info(
        "connector test ok connection=%s duration_ms=%d",
        connection_id, int((time.monotonic() - started) * 1000),
    )
    return {"ok": True, "detail": ctx.redact(detail)}


def _record_test(db: AnyDB, row: dict, *, ok: bool, detail: str | None = None) -> None:
    row["status"] = "connected" if ok else "error"
    row["last_tested_at"] = now_iso()
    row["last_error"] = None if ok else (detail or "Connection test failed")[:500]
    db.set(CONNECTOR_CONNECTIONS, str(row["id"]), row)


def action_is_write(
    db: AnyDB, workspace_id: str, connection_id: str, action_name: str
) -> bool:
    """True when the named action writes outside AgentOS."""
    connector, _row, _ctx = _context(db, workspace_id, connection_id)
    action = connector.action(action_name)
    if action is None:
        raise _not_found("Action")
    return bool(action.write)


async def run_action(
    db: AnyDB,
    workspace_id: str,
    connection_id: str,
    action_name: str,
    params: dict | None = None,
) -> dict:
    """Run one action; upstream failures return ok:false, not HTTP errors.

    Caller errors (unknown connection/action, bad params) raise
    ConnectorServiceError with the HTTP status for the router.
    """
    connector, row, ctx = _context(db, workspace_id, connection_id)
    action = connector.action(action_name)
    if action is None:
        raise _not_found("Action")
    clean_params = validate_params(action, params or {})
    started = time.monotonic()
    try:
        result = await action.handler(ctx, clean_params)
    except ConnectorError as exc:
        _record_test(db, row, ok=False, detail=ctx.redact(exc.message))
        logger.info(
            "connector action failed connection=%s action=%s status=%s",
            connection_id, action_name, exc.status_code,
        )
        return {
            "ok": False,
            "detail": ctx.redact(exc.message),
            "result": {
                "error": ctx.redact(exc.message),
                "status_code": exc.status_code,
                "retryable": exc.retryable,
            },
        }
    except Exception as exc:
        _record_test(db, row, ok=False, detail=ctx.redact(f"Action failed: {exc}"))
        logger.warning(
            "connector action crashed connection=%s action=%s error=%s",
            connection_id, action_name, exc.__class__.__name__,
        )
        return {
            "ok": False,
            "detail": ctx.redact(f"Action failed: {exc}"),
            "result": {"error": ctx.redact(f"Action failed: {exc}")},
        }
    _record_test(db, row, ok=True)
    logger.info(
        "connector action ok connection=%s action=%s write=%s duration_ms=%d",
        connection_id, action_name, action.write,
        int((time.monotonic() - started) * 1000),
    )
    return {"ok": True, "result": sanitize(result)}


async def execute_connector_tool(
    db: AnyDB, tool: dict, params: dict | None, workspace_id: str | None
) -> dict:
    """Tool-runner entry point (execution_engine dispatch branch).

    Returns the builtin-tool shape: {ok, data} or {ok, error,
    retryable}. The connection is re-checked against the tool's
    workspace on every call, so a deleted connection or a tool moved
    across workspaces fails closed.
    """
    tool_params = tool.get("parameters") or {}
    connection_id = str(tool_params.get("connector_connection_id") or "")
    action_name = str(tool_params.get("connector_action") or "")
    effective_workspace = str(workspace_id or tool.get("workspace_id") or "")
    if not connection_id or not action_name or not effective_workspace:
        return {"ok": False, "error": "Connector tool is missing its binding"}
    if str(tool.get("workspace_id") or "") != effective_workspace:
        return {
            "ok": False,
            "error": "Connector tool does not belong to this workspace",
        }
    try:
        outcome = await run_action(
            db, effective_workspace, connection_id, action_name, params or {}
        )
    except ConnectorError as exc:
        return {"ok": False, "error": exc.message, "retryable": exc.retryable}
    if outcome["ok"]:
        return {"ok": True, "data": outcome["result"]}
    result = outcome["result"] or {}
    return {
        "ok": False,
        "error": result.get("error") or "Connector action failed",
        "retryable": bool(result.get("retryable")),
    }


def is_connector_tool(tool: dict) -> bool:
    params = tool.get("parameters") or {}
    return bool(params.get("connector_connection_id")) and bool(
        params.get("connector_action")
    )
