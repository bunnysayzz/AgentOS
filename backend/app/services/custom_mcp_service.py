"""Custom MCP servers - add any MCP server by URL (Firestore).

Remote servers speak Streamable HTTP first, SSE second. Auth is none,
Bearer, or custom headers; header values may reference {{secrets.NAME}},
resolved server-side at call time only. stdio is admin-only, disabled by
default, and gated by an explicit command allowlist when enabled: a
hosted multi-tenant server cannot safely spawn user processes per
tenant (the Open WebUI / Flowise rule). Every user-supplied URL passes
the SSRF guardrail in hosted mode.

Auth tokens and header/env maps are Fernet-encrypted at rest (same
scheme as provider keys and secrets). API responses carry names only,
never values. Enabled servers expose their tools to agents in the same
workspace: the execution engine synthesizes tool schemas from the stored
tools/list result and calls back through here.
"""

import asyncio
import json
from datetime import datetime, timezone

import httpx

from app.core.collections import CUSTOM_MCP_SERVERS
from app.core.config import settings
from app.core.db import AnyDB, AttrDict, new_id, now_iso
from app.schemas.mcp import CustomMCPServerCreate, CustomMCPServerUpdate
from app.services import secret_service
from app.services.health_state import health_state
from app.services.ssrf_guard import SSRFBlockedError, check_url_allowed, pinned_target

TRANSPORTS = ("streamable-http", "sse", "stdio")
AUTH_TYPES = ("none", "bearer", "headers")

_MCP_CLIENT_INFO = {"name": "agentos", "version": settings.VERSION}


class CustomMCPError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        self.message = message
        self.status_code = status_code
        super().__init__(self.message)


# ─── stdio gating ────────────────────────────────────────


def stdio_enabled() -> bool:
    """stdio servers are off unless the operator turns them on."""
    return bool(settings.AGENTOS_MCP_STDIO_ENABLED)


def stdio_allowed_commands() -> list[str]:
    """Explicit command allowlist, e.g. AGENTOS_MCP_STDIO_ALLOWED_COMMANDS=npx,uvx."""
    raw = (settings.AGENTOS_MCP_STDIO_ALLOWED_COMMANDS or "").strip()
    if not raw:
        return []
    return [c.strip() for c in raw.split(",") if c.strip()]


def _check_stdio(command: str | None) -> None:
    if not stdio_enabled():
        raise CustomMCPError(
            "stdio MCP servers are disabled on this instance. Ask an admin "
            "to enable them (AGENTOS_MCP_STDIO_ENABLED) with an explicit "
            "command allowlist, or use a remote HTTP server instead."
        )
    allowed = stdio_allowed_commands()
    if not allowed:
        raise CustomMCPError(
            "stdio MCP servers are enabled but no command allowlist is set "
            "(AGENTOS_MCP_STDIO_ALLOWED_COMMANDS). Refusing to run an "
            "unlisted command."
        )
    if (command or "").strip() not in allowed:
        raise CustomMCPError(
            f"Command '{command}' is not on the stdio allowlist "
            f"({', '.join(allowed)})."
        )


# ─── Validation ──────────────────────────────────────────


def _validate_server_fields(data: dict) -> None:
    """Validate a create/update payload (raises CustomMCPError)."""
    transport = data.get("transport") or "streamable-http"
    if transport not in TRANSPORTS:
        raise CustomMCPError(f"Unknown transport '{transport}'")
    if transport in ("streamable-http", "sse"):
        url = (data.get("url") or "").strip()
        if not url:
            raise CustomMCPError("A remote MCP server needs a URL")
        try:
            check_url_allowed(url)
        except SSRFBlockedError as e:
            raise CustomMCPError(str(e))
    if transport == "stdio":
        _check_stdio(data.get("command"))
    auth_type = data.get("auth_type") or "none"
    if auth_type not in AUTH_TYPES:
        raise CustomMCPError(f"Unknown auth type '{auth_type}'")
    if auth_type == "bearer" and not (data.get("auth_token") or "").strip():
        raise CustomMCPError("Bearer auth needs a token (or {{secrets.NAME}})")


# ─── Storage ─────────────────────────────────────────────


def _encrypt_blob(values: dict | None) -> str | None:
    if not values:
        return None
    return secret_service.encrypt_value(json.dumps(values))


def _decrypt_blob(blob: str | None) -> dict:
    if not blob:
        return {}
    try:
        parsed = json.loads(secret_service.decrypt_value(blob))
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _public_server(row: dict) -> dict:
    """Server row safe to return: no token, no header/env values."""
    headers = _decrypt_blob(row.get("encrypted_headers"))
    env = _decrypt_blob(row.get("encrypted_env"))
    return {
        "id": row.get("id"),
        "workspace_id": row.get("workspace_id"),
        "name": row.get("name"),
        "url": row.get("url"),
        "transport": row.get("transport"),
        "auth_type": row.get("auth_type"),
        "has_auth_token": bool(row.get("encrypted_auth_token")),
        "header_names": sorted(headers.keys()),
        "env_names": sorted(env.keys()),
        "command": row.get("command"),
        "args": row.get("args"),
        "timeout_seconds": row.get("timeout_seconds") or 15,
        "enabled": row.get("enabled", True),
        "tool_count": row.get("tool_count"),
        "tools": row.get("tools"),
        "tool_pins": row.get("tool_pins") or {},
        "tool_arg_policies": row.get("tool_arg_policies") or {},
        "health": health_state(row.get("last_tested_at"), row.get("last_error")),
        "last_tested_at": row.get("last_tested_at"),
        "last_error": row.get("last_error"),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
    }


def _row_workspace(row: dict) -> str | None:
    return row.get("workspace_id")


async def list_custom_mcp_servers(
    db: AnyDB, workspace_id: str | None, include_instance: bool = False
) -> list[dict]:
    """Servers for a workspace (plus instance-level ones when asked)."""
    rows = db.query(CUSTOM_MCP_SERVERS)
    out = []
    for row in rows:
        ws = _row_workspace(row)
        if ws is not None and str(ws) == str(workspace_id):
            out.append(_public_server(row))
        elif ws is None and include_instance:
            out.append(_public_server(row))
    out.sort(key=lambda r: (r.get("name") or "").lower())
    return out


async def list_instance_mcp_servers(db: AnyDB) -> list[dict]:
    """Instance-level servers (admins only)."""
    rows = [r for r in db.query(CUSTOM_MCP_SERVERS) if _row_workspace(r) is None]
    rows.sort(key=lambda r: (r.get("name") or "").lower())
    return [_public_server(r) for r in rows]


async def get_custom_mcp_server(db: AnyDB, server_id: str) -> dict | None:
    return db.get(CUSTOM_MCP_SERVERS, str(server_id))


async def create_custom_mcp_server(
    db: AnyDB, workspace_id: str | None, data_in: CustomMCPServerCreate
) -> tuple[dict, dict]:
    """Create a server, then test it right away (Dify/n8n pattern).

    A failed test does not block the save: the server is stored with the
    error on it and the result is returned alongside, so a bad URL or key
    fails loudly at add time instead of at first chat.
    """
    data = data_in.model_dump()
    _validate_server_fields(data)
    row = AttrDict({
        "id": new_id(),
        "workspace_id": str(workspace_id) if workspace_id else None,
        "name": data["name"].strip(),
        "url": (data.get("url") or "").strip() or None,
        "transport": data.get("transport") or "streamable-http",
        "auth_type": data.get("auth_type") or "none",
        "encrypted_auth_token": (
            secret_service.encrypt_value(data["auth_token"])
            if (data.get("auth_token") or "").strip()
            else None
        ),
        "encrypted_headers": _encrypt_blob(data.get("headers")),
        "encrypted_env": _encrypt_blob(data.get("env")),
        "command": (data.get("command") or "").strip() or None,
        "args": data.get("args") or [],
        "timeout_seconds": data.get("timeout_seconds") or 15,
        "enabled": True,
        "tool_count": None,
        "tools": None,
        "last_tested_at": None,
        "last_error": None,
        "created_at": now_iso(),
        "updated_at": now_iso(),
    })
    db.set(CUSTOM_MCP_SERVERS, row["id"], row)
    result = await test_custom_mcp_server(db, row)
    return _public_server(db.get(CUSTOM_MCP_SERVERS, row["id"])), result


async def update_custom_mcp_server(
    db: AnyDB, server: dict, data_in: CustomMCPServerUpdate
) -> tuple[dict, dict | None]:
    """Update a server. URL/transport/auth changes re-run the test."""
    data = data_in.model_dump(exclude_unset=True)
    merged = {
        "transport": data.get("transport", server.get("transport")),
        "url": data.get("url", server.get("url")),
        "auth_type": data.get("auth_type", server.get("auth_type")),
        "auth_token": data.get("auth_token", None),
        "command": data.get("command", server.get("command")),
    }
    # A bearer update without a new token keeps the stored one.
    if merged["auth_type"] == "bearer" and not merged["auth_token"]:
        merged["auth_token"] = "keep"
    _validate_server_fields(merged)
    if "name" in data and data["name"]:
        server["name"] = data["name"].strip()
    if "url" in data:
        server["url"] = (data.get("url") or "").strip() or None
    if "transport" in data:
        server["transport"] = data["transport"]
    if "auth_type" in data:
        server["auth_type"] = data["auth_type"]
    if data.get("auth_token"):
        server["encrypted_auth_token"] = secret_service.encrypt_value(data["auth_token"])
    if "headers" in data:
        server["encrypted_headers"] = _encrypt_blob(data.get("headers"))
    if "command" in data:
        server["command"] = (data.get("command") or "").strip() or None
    if "args" in data:
        server["args"] = data.get("args") or []
    if "timeout_seconds" in data and data.get("timeout_seconds"):
        server["timeout_seconds"] = data["timeout_seconds"]
    if "env" in data:
        server["encrypted_env"] = _encrypt_blob(data.get("env"))
    if "enabled" in data:
        server["enabled"] = bool(data["enabled"])
    server["updated_at"] = now_iso()
    db.set(CUSTOM_MCP_SERVERS, server["id"], server)
    retest = any(k in data for k in ("url", "transport", "auth_type", "auth_token", "headers", "command", "args", "env", "timeout_seconds"))
    result = await test_custom_mcp_server(db, server) if retest else None
    return _public_server(db.get(CUSTOM_MCP_SERVERS, server["id"])), result


async def delete_custom_mcp_server(db: AnyDB, server: dict) -> None:
    db.delete(CUSTOM_MCP_SERVERS, server["id"])


async def set_custom_mcp_server_enabled(db: AnyDB, server: dict, enabled: bool) -> dict:
    server["enabled"] = bool(enabled)
    server["updated_at"] = now_iso()
    db.set(CUSTOM_MCP_SERVERS, server["id"], server)
    return _public_server(server)


# ─── Auth + secret refs ──────────────────────────────────


async def _resolved_headers(db: AnyDB, server: dict) -> dict[str, str]:
    """Auth headers with {{secrets.NAME}} refs resolved server-side."""
    workspace_id = _row_workspace(server)
    headers: dict[str, str] = {}
    if (server.get("auth_type") or "none") == "bearer":
        token = None
        if server.get("encrypted_auth_token"):
            try:
                token = secret_service.decrypt_value(server["encrypted_auth_token"])
            except Exception:
                token = None
        if token:
            token = await secret_service.resolve_secret_refs(db, workspace_id, token)
            headers["Authorization"] = f"Bearer {token}"
    for key, value in _decrypt_blob(server.get("encrypted_headers")).items():
        headers[key] = await secret_service.resolve_secret_refs(db, workspace_id, str(value))
    return headers


async def _resolved_env(db: AnyDB, server: dict) -> dict[str, str]:
    """stdio env with {{secrets.NAME}} refs resolved server-side."""
    workspace_id = _row_workspace(server)
    env = _decrypt_blob(server.get("encrypted_env"))
    return await secret_service.resolve_secret_refs_in_dict(db, workspace_id, env)


# ─── MCP protocol (JSON-RPC over HTTP / SSE / stdio) ─────


def _parse_sse_payloads(text: str) -> list[dict]:
    """Pull JSON-RPC messages out of an SSE stream body."""
    messages = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload == "[DONE]":
            continue
        try:
            parsed = json.loads(payload)
        except Exception:
            continue
        if isinstance(parsed, dict):
            messages.append(parsed)
    return messages


def _rpc_result(payload: dict) -> dict | None:
    """Result of a JSON-RPC response, or None when it carries an error."""
    if not isinstance(payload, dict):
        return None
    if "error" in payload and payload["error"]:
        return None
    return payload.get("result")


def _rpc_error(payload: dict) -> str | None:
    if isinstance(payload, dict) and payload.get("error"):
        err = payload["error"]
        if isinstance(err, dict):
            return str(err.get("message") or err)
        return str(err)
    return None


def _pin(url: str, headers: dict) -> tuple[str, dict, dict | None]:
    """Send-time SSRF pin for one MCP request.

    Connects to the exact IP the guard checked; Host and TLS SNI
    keep the typed hostname. Raises CustomMCPError when blocked.
    """
    try:
        target = pinned_target(url)
    except SSRFBlockedError as e:
        raise CustomMCPError(str(e)) from None
    return target.url, {**headers, **target.headers}, target.extensions or None


def _resolve_sse_endpoint(base_url: str, endpoint: str) -> str:
    """Validate the POST endpoint an SSE stream hands back.

    The endpoint comes from the server, and our next request carries
    the server's auth headers, so it must stay on the same origin
    the user configured. A stream pointing at another host (or at
    a private address) is refused instead of followed with
    credentials attached.
    """
    from urllib.parse import urljoin, urlparse

    resolved = urljoin(base_url, (endpoint or "").strip())
    base = urlparse(base_url)
    target = urlparse(resolved)
    if (target.scheme, target.hostname, target.port) != (
        base.scheme, base.hostname, base.port
    ):
        raise CustomMCPError(
            "SSE stream pointed at a different origin "
            f"({target.scheme}://{target.netloc}); refusing to send "
            "auth headers there."
        )
    try:
        check_url_allowed(resolved)
    except SSRFBlockedError as e:
        raise CustomMCPError(str(e)) from None
    return resolved


async def _post_jsonrpc(
    client: httpx.AsyncClient, url: str, headers: dict, method: str, params: dict, req_id: int
) -> tuple[dict | None, str | None, str | None]:
    """One JSON-RPC call. Returns (result, error, session_id)."""
    body = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
    send_url, send_headers, extensions = _pin(url, headers)
    resp = await client.post(
        send_url, json=body, headers=send_headers, extensions=extensions
    )
    session_id = resp.headers.get("mcp-session-id") or resp.headers.get("Mcp-Session-Id")
    content_type = (resp.headers.get("content-type") or "").lower()
    if resp.status_code >= 400:
        return None, f"HTTP {resp.status_code}", session_id
    if "text/event-stream" in content_type:
        messages = _parse_sse_payloads(resp.text)
        for msg in messages:
            err = _rpc_error(msg)
            if err:
                return None, err, session_id
            result = _rpc_result(msg)
            if result is not None:
                return result, None, session_id
        return None, "Empty response from MCP server", session_id
    try:
        payload = resp.json()
    except Exception:
        return None, "MCP server did not return JSON", session_id
    err = _rpc_error(payload)
    if err:
        return None, err, session_id
    return _rpc_result(payload), None, session_id


async def _list_tools_via_http(client: httpx.AsyncClient, url: str, headers: dict) -> list[dict]:
    """initialize, then tools/list, over one Streamable HTTP endpoint.

    tools/list is paginated by cursor: keep asking until the server
    stops returning nextCursor, so a server with more than one page of
    tools does not silently lose the rest.
    """
    result, error, session_id = await _post_jsonrpc(
        client, url, headers, "initialize",
        {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": _MCP_CLIENT_INFO},
        req_id=1,
    )
    if error:
        raise CustomMCPError(f"initialize failed: {error}")
    if session_id:
        headers = {**headers, "Mcp-Session-Id": session_id}
    # Best-effort initialized notification; some servers 404 it, ignore that.
    try:
        send_url, send_headers, extensions = _pin(url, headers)
        await client.post(
            send_url,
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            headers=send_headers,
            extensions=extensions,
        )
    except Exception:
        pass
    tools: list[dict] = []
    cursor: str | None = None
    req_id = 2
    while True:
        params: dict = {"cursor": cursor} if cursor else {}
        result, error, _ = await _post_jsonrpc(
            client, url, headers, "tools/list", params, req_id=req_id
        )
        req_id += 1
        if error:
            raise CustomMCPError(f"tools/list failed: {error}")
        tools.extend((result or {}).get("tools") or [])
        cursor = (result or {}).get("nextCursor")
        if not cursor:
            break
    return [
        {
            "name": t.get("name"),
            "description": t.get("description") or "",
            "inputSchema": t.get("inputSchema") or {"type": "object", "properties": {}},
            "annotations": t.get("annotations") or {},
        }
        for t in tools
        if isinstance(t, dict) and t.get("name")
    ]


async def _list_tools_via_sse(client: httpx.AsyncClient, url: str, headers: dict) -> list[dict]:
    """SSE transport: GET the stream, find the endpoint event, POST there."""
    send_url, sse_headers, extensions = _pin(
        url, {**headers, "Accept": "text/event-stream"}
    )
    endpoint = None
    try:
        async with client.stream(
            "GET", send_url, headers=sse_headers, extensions=extensions
        ) as resp:
            if resp.status_code >= 400:
                raise CustomMCPError(f"HTTP {resp.status_code} opening SSE stream")
            async for line in resp.aiter_lines():
                line = (line or "").strip()
                if line.startswith("event:") and "endpoint" in line:
                    continue
                if line.startswith("data:"):
                    endpoint = line[5:].strip()
                    break
    except CustomMCPError:
        raise
    except Exception as e:
        raise CustomMCPError(f"Could not open SSE stream: {e}")
    if not endpoint:
        raise CustomMCPError("SSE stream gave no endpoint event")
    endpoint = _resolve_sse_endpoint(url, endpoint)
    return await _list_tools_via_http(client, endpoint, headers)


async def _list_tools_via_stdio(db: AnyDB, server: dict, timeout_seconds: int = 15) -> list[dict]:
    """stdio transport: spawn the allowlisted command, speak JSON-RPC."""
    import os

    env = {**os.environ, **(await _resolved_env(db, server))}
    command = (server.get("command") or "").strip()
    args = server.get("args") or []
    try:
        proc = await asyncio.create_subprocess_exec(
            command, *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
    except Exception as e:
        raise CustomMCPError(f"Could not start '{command}': {e}")

    async def _rpc(method: str, params: dict, req_id: int) -> dict:
        body = json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}) + "\n"
        proc.stdin.write(body.encode())
        await proc.stdin.drain()
        line = await asyncio.wait_for(proc.stdout.readline(), timeout=timeout_seconds)
        if not line:
            raise CustomMCPError(f"stdio server '{command}' closed the connection")
        try:
            payload = json.loads(line.decode())
        except Exception:
            raise CustomMCPError("stdio server did not return JSON")
        err = _rpc_error(payload)
        if err:
            raise CustomMCPError(f"{method} failed: {err}")
        return _rpc_result(payload) or {}

    try:
        await _rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": _MCP_CLIENT_INFO}, 1)
        proc.stdin.write(b'{"jsonrpc": "2.0", "method": "notifications/initialized"}\n')
        await proc.stdin.drain()
        result = await _rpc("tools/list", {}, 2)
    finally:
        try:
            proc.terminate()
            await asyncio.wait_for(proc.wait(), timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
    tools = result.get("tools") or []
    return [
        {
            "name": t.get("name"),
            "description": t.get("description") or "",
            "inputSchema": t.get("inputSchema") or {"type": "object", "properties": {}},
            "annotations": t.get("annotations") or {},
        }
        for t in tools
        if isinstance(t, dict) and t.get("name")
    ]


def _server_timeout(server: dict) -> int:
    """Per-server timeout in seconds (5-120, default 15)."""
    try:
        return max(5, min(120, int(server.get("timeout_seconds") or 15)))
    except (TypeError, ValueError):
        return 15


async def _probe_tools(db: AnyDB, server: dict) -> list[dict]:
    """List a server's tools over its transport (raises CustomMCPError)."""
    transport = server.get("transport") or "streamable-http"
    if transport == "stdio":
        return await _list_tools_via_stdio(db, server, _server_timeout(server))
    url = (server.get("url") or "").strip()
    try:
        check_url_allowed(url)
    except SSRFBlockedError as e:
        raise CustomMCPError(str(e))
    headers = await _resolved_headers(db, server)
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        **headers,
    }
    try:
        async with httpx.AsyncClient(timeout=_server_timeout(server), trust_env=False) as client:
            if transport == "sse":
                return await _list_tools_via_sse(client, url, headers)
            return await _list_tools_via_http(client, url, headers)
    except CustomMCPError:
        raise
    except secret_service.SecretRefError as e:
        raise CustomMCPError(str(e.message))
    except httpx.HTTPError as e:
        raise CustomMCPError(f"Could not reach the MCP server: {e}")
    except Exception as e:
        raise CustomMCPError(str(e))


async def verify_custom_mcp_server(
    db: AnyDB, workspace_id: str | None, data_in: CustomMCPServerCreate
) -> dict:
    """Verify Connection (Open WebUI pattern): handshake + tool discovery
    against an unsaved server config. Nothing is stored; the form shows
    the discovered tool count (or the server's error) before Save."""
    data = data_in.model_dump()
    _validate_server_fields(data)
    row = AttrDict({
        "id": "preview",
        "workspace_id": str(workspace_id) if workspace_id else None,
        "name": data["name"].strip(),
        "url": (data.get("url") or "").strip() or None,
        "transport": data.get("transport") or "streamable-http",
        "auth_type": data.get("auth_type") or "none",
        "encrypted_auth_token": (
            secret_service.encrypt_value(data["auth_token"])
            if (data.get("auth_token") or "").strip()
            else None
        ),
        "encrypted_headers": _encrypt_blob(data.get("headers")),
        "encrypted_env": _encrypt_blob(data.get("env")),
        "command": (data.get("command") or "").strip() or None,
        "args": data.get("args") or [],
        "timeout_seconds": data.get("timeout_seconds") or 15,
        "enabled": True,
        "tool_count": None,
        "tools": None,
        "last_tested_at": None,
        "last_error": None,
    })
    try:
        tools = await _probe_tools(db, row)
        message = (
            f"Connected: {len(tools)} tool{'s' if len(tools) != 1 else ''} found"
            if tools
            else "Connected, but the server lists no tools"
        )
        return {"server_id": "preview", "success": True, "message": message, "tools": tools}
    except CustomMCPError as e:
        return {"server_id": "preview", "success": False, "message": e.message, "tools": []}
    except Exception as e:
        return {"server_id": "preview", "success": False, "message": str(e), "tools": []}


async def test_custom_mcp_server(db: AnyDB, server: dict) -> dict:
    """Test a server (initialize + tools/list) and store the outcome."""
    server_id = server["id"]
    try:
        tools = await _probe_tools(db, server)
        message = (
            f"Connected: {len(tools)} tool{'s' if len(tools) != 1 else ''} found"
            if tools
            else "Connected, but the server lists no tools"
        )
        success, error = True, None
    except CustomMCPError as e:
        tools, message, success, error = [], e.message, False, e.message
    except Exception as e:
        tools, message, success, error = [], str(e), False, str(e)
    fresh = db.get(CUSTOM_MCP_SERVERS, server_id)
    changed_tools: list[str] = []
    if fresh is not None:
        fresh["last_tested_at"] = datetime.now(timezone.utc).isoformat()
        fresh["last_error"] = error
        fresh["tool_count"] = len(tools) if success else fresh.get("tool_count")
        fresh["tools"] = tools if success else fresh.get("tools")
        if success:
            from app.services import governance_service

            changed_tools = governance_service.apply_tool_pins(db, fresh, tools)
        fresh["updated_at"] = now_iso()
        db.set(CUSTOM_MCP_SERVERS, server_id, fresh)
    return {"server_id": server_id, "success": success, "message": message,
            "tools": tools, "changed_tools": changed_tools}


# ─── Refresh (T-24: MCP tool lists go stale) ─────────────────────


def _schema_hash(schema: dict | None) -> str:
    """Stable hash of a tool input schema, so a renamed parameter (or any
    schema change) counts as a changed tool and the run trace records
    the new schema instead of calling the old one."""
    import hashlib

    return hashlib.sha256(
        json.dumps(schema or {}, sort_keys=True, default=str).encode()
    ).hexdigest()


def _snapshot_age_minutes(server: dict) -> float | None:
    """Minutes since the stored tools/list snapshot, None when never tested."""
    tested_at = server.get("last_tested_at")
    if not tested_at:
        return None
    try:
        tested = datetime.fromisoformat(str(tested_at).replace("Z", "+00:00"))
    except Exception:
        return None
    if tested.tzinfo is None:
        tested = tested.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - tested).total_seconds() / 60.0


async def refresh_server_tools(
    db: AnyDB, server: dict, force: bool = False
) -> dict:
    """Re-list one server's tools and store the diff.

    Returns {server_id, added, removed, changed, tools, error}. A failed
    probe keeps the old snapshot and reports the error on the row; it
    never deletes tools the server used to have, because a blip should
    not wipe an agent's tool list. ``force`` re-lists even a fresh
    snapshot (the manual refresh button); otherwise a snapshot younger
    than 15 minutes is returned as-is.
    """
    server_id = str(server["id"])
    age = _snapshot_age_minutes(server)
    if not force and age is not None and age < 15:
        return {
            "server_id": server_id,
            "added": [],
            "removed": [],
            "changed": [],
            "tools": server.get("tools") or [],
            "error": None,
            "refreshed": False,
        }
    old_tools = server.get("tools") or []
    old_by_name = {t.get("name"): t for t in old_tools if isinstance(t, dict) and t.get("name")}
    try:
        tools = await _probe_tools(db, server)
        error = None
    except CustomMCPError as e:
        tools, error = None, e.message
    except Exception as e:
        tools, error = None, str(e)
    fresh = db.get(CUSTOM_MCP_SERVERS, server_id)
    if fresh is None:
        return {
            "server_id": server_id,
            "added": [],
            "removed": [],
            "changed": [],
            "tools": old_tools,
            "error": error or "server row not found",
            "refreshed": False,
        }
    if tools is None:
        fresh["last_tested_at"] = datetime.now(timezone.utc).isoformat()
        fresh["last_error"] = error
        fresh["updated_at"] = now_iso()
        db.set(CUSTOM_MCP_SERVERS, server_id, fresh)
        return {
            "server_id": server_id,
            "added": [],
            "removed": [],
            "changed": [],
            "tools": old_tools,
            "error": error,
            "refreshed": False,
        }
    new_by_name = {t.get("name"): t for t in tools if isinstance(t, dict) and t.get("name")}
    added = sorted(set(new_by_name) - set(old_by_name))
    removed = sorted(set(old_by_name) - set(new_by_name))
    changed = sorted(
        name
        for name in set(new_by_name) & set(old_by_name)
        if _schema_hash(new_by_name[name].get("inputSchema"))
        != _schema_hash(old_by_name[name].get("inputSchema"))
        or (new_by_name[name].get("description") or "")
        != (old_by_name[name].get("description") or "")
    )
    fresh["tools"] = tools
    fresh["tool_count"] = len(tools)
    fresh["last_tested_at"] = datetime.now(timezone.utc).isoformat()
    fresh["last_error"] = None
    from app.services import governance_service

    pin_changed = governance_service.apply_tool_pins(db, fresh, tools)
    changed = sorted(set(changed) | set(pin_changed))
    fresh["updated_at"] = now_iso()
    db.set(CUSTOM_MCP_SERVERS, server_id, fresh)
    return {
        "server_id": server_id,
        "added": added,
        "removed": removed,
        "changed": changed,
        "tools": tools,
        "error": None,
        "refreshed": True,
    }


async def refresh_all_stale_servers(db: AnyDB, max_age_minutes: int = 60) -> dict:
    """Hourly refresh hook: re-list every enabled server whose snapshot
    is older than ``max_age_minutes`` (or never tested). Best-effort
    per server; one dead server never stops the rest. Returns
    {refreshed: [server ids], failed: [{server_id, error}]}. Callers
    (a cron, the reaper, an operator) run this on a schedule; the
    run-start re-list in :func:`list_enabled_mcp_tools` covers
    freshness between runs."""
    refreshed: list[str] = []
    failed: list[dict] = []
    for row in db.query(CUSTOM_MCP_SERVERS):
        if not row.get("enabled", True):
            continue
        age = _snapshot_age_minutes(row)
        if age is not None and age < max_age_minutes:
            continue
        result = await refresh_server_tools(db, row, force=False)
        if result.get("error"):
            failed.append({"server_id": str(row["id"]), "error": result["error"]})
        elif result.get("refreshed"):
            refreshed.append(str(row["id"]))
    return {"refreshed": refreshed, "failed": failed}


async def call_custom_mcp_tool(
    db: AnyDB, workspace_id: str | None, server_id: str, tool_name: str, args: dict
) -> dict:
    """Call one tool on a remote MCP server (agent execution path)."""
    server = await get_custom_mcp_server(db, server_id)
    if server is None:
        return {"ok": False, "error": f"MCP server '{server_id}' not found"}
    if not server.get("enabled", True):
        return {"ok": False, "error": f"MCP server '{server.get('name')}' is disabled"}
    if _row_workspace(server) is not None and workspace_id is not None:
        if str(_row_workspace(server)) != str(workspace_id):
            return {"ok": False, "error": "MCP server belongs to another workspace"}
    from app.services import governance_service

    blocked = governance_service.mcp_tool_block_reason(
        db, server, tool_name, args or {})
    if blocked:
        return {"ok": False, "error": blocked}
    killed = governance_service.kill_block_reason(
        db, workspace_id or _row_workspace(server), "tool",
        f"mcp:{server_id}:{tool_name}")
    if killed:
        return {"ok": False, "error": killed}
    transport = server.get("transport") or "streamable-http"
    try:
        if transport == "stdio":
            return await _call_stdio_tool(db, server, tool_name, args)
        url = (server.get("url") or "").strip()
        check_url_allowed(url)
        headers = await _resolved_headers(db, server)
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            **headers,
        }
        async with httpx.AsyncClient(timeout=_server_timeout(server), trust_env=False) as client:
            post_url = url
            if transport == "sse":
                post_url = await _sse_endpoint(client, url, headers)
            result, error, session_id = await _post_jsonrpc(
                client, post_url, headers, "initialize",
                {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": _MCP_CLIENT_INFO},
                req_id=1,
            )
            if error:
                return {"ok": False, "error": f"initialize failed: {error}"}
            if session_id:
                headers = {**headers, "Mcp-Session-Id": session_id}
            try:
                send_url, send_headers, extensions = _pin(post_url, headers)
                await client.post(
                    send_url,
                    json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                    headers=send_headers,
                    extensions=extensions,
                )
            except Exception:
                pass
            result, error, _ = await _post_jsonrpc(
                client, post_url, headers, "tools/call",
                {"name": tool_name, "arguments": args or {}},
                req_id=2,
            )
            if error:
                return {"ok": False, "error": error}
            return {"ok": True, "data": result}
    except CustomMCPError as e:
        return {"ok": False, "error": e.message}
    except secret_service.SecretRefError as e:
        return {"ok": False, "error": e.message}
    except Exception as e:
        return {"ok": False, "error": str(e)}


async def _sse_endpoint(client: httpx.AsyncClient, url: str, headers: dict) -> str:
    """Resolve an SSE server's POST endpoint from its event stream."""
    send_url, sse_headers, extensions = _pin(
        url, {**headers, "Accept": "text/event-stream"}
    )
    endpoint = None
    async with client.stream(
        "GET", send_url, headers=sse_headers, extensions=extensions
    ) as resp:
        if resp.status_code >= 400:
            raise CustomMCPError(f"HTTP {resp.status_code} opening SSE stream")
        async for line in resp.aiter_lines():
            line = (line or "").strip()
            if line.startswith("data:"):
                endpoint = line[5:].strip()
                break
    if not endpoint:
        raise CustomMCPError("SSE stream gave no endpoint event")
    return _resolve_sse_endpoint(url, endpoint)


async def _call_stdio_tool(db: AnyDB, server: dict, tool_name: str, args: dict) -> dict:
    """Call one tool on a stdio server (only when stdio is enabled)."""
    import os

    _check_stdio(server.get("command"))
    env = {**os.environ, **(await _resolved_env(db, server))}
    # Run the allowlist entry itself, never the stored string: stdio
    # is off by default and _check_stdio refuses unlisted commands.
    requested = (server.get("command") or "").strip()
    command = next(c for c in stdio_allowed_commands() if c == requested)
    # codeql[py/command-line-injection]
    proc = await asyncio.create_subprocess_exec(  # lgtm[py/path-injection]
        command, *(server.get("args") or []),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )

    async def _rpc(method: str, params: dict, req_id: int) -> dict:
        body = json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}) + "\n"
        proc.stdin.write(body.encode())
        await proc.stdin.drain()
        line = await asyncio.wait_for(proc.stdout.readline(), timeout=_server_timeout(server))
        if not line:
            raise CustomMCPError(f"stdio server '{command}' closed the connection")
        payload = json.loads(line.decode())
        err = _rpc_error(payload)
        if err:
            raise CustomMCPError(f"{method} failed: {err}")
        return _rpc_result(payload) or {}

    try:
        await _rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": _MCP_CLIENT_INFO}, 1)
        proc.stdin.write(b'{"jsonrpc": "2.0", "method": "notifications/initialized"}\n')
        await proc.stdin.drain()
        result = await _rpc("tools/call", {"name": tool_name, "arguments": args or {}}, 2)
        return {"ok": True, "data": result}
    except CustomMCPError as e:
        return {"ok": False, "error": e.message}
    except Exception as e:
        return {"ok": False, "error": str(e)}
    finally:
        try:
            proc.terminate()
            await asyncio.wait_for(proc.wait(), timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


# ─── Agent tool bridge ───────────────────────────────────


async def list_enabled_mcp_tools(
    db: AnyDB, workspace_id: str | None
) -> tuple[list[dict], list[dict]]:
    """Synthetic tool rows for every enabled server in a workspace.

    The execution engine treats these like registered tools: the schema
    comes from the stored tools/list result, and calls route back through
    :func:`call_custom_mcp_tool`. Instance-level servers (admins) are
    included for every workspace.

    Returns (tools, unavailable). A dead or empty server never raises
    here: its tools are skipped and it lands in ``unavailable`` with
    the reason, so one dead server cannot fail every agent in the
    workspace (T-10). The loud failure stays at server add/test time.

    Staleness: a snapshot older than 15 minutes is re-listed
    best-effort at run start; a failed refresh keeps the old snapshot
    and is logged, it never fails the run by itself.
    """
    import logging

    logger = logging.getLogger(__name__)
    rows = db.query(CUSTOM_MCP_SERVERS)
    tools: list[dict] = []
    unavailable: list[dict] = []
    for row in rows:
        ws = _row_workspace(row)
        if ws is not None and workspace_id is not None and str(ws) != str(workspace_id):
            continue
        if not row.get("enabled", True):
            continue
        age = _snapshot_age_minutes(row)
        if age is None or age >= 15:
            try:
                result = await refresh_server_tools(db, row, force=False)
                if result.get("error"):
                    logger.warning(
                        "MCP server '%s' refresh failed, keeping old snapshot: %s",
                        row.get("name"), result["error"],
                    )
                    row = db.get(CUSTOM_MCP_SERVERS, row["id"]) or row
                else:
                    row = db.get(CUSTOM_MCP_SERVERS, row["id"]) or row
            except Exception as exc:  # noqa: BLE001 - refresh must not fail the run
                logger.warning(
                    "MCP server '%s' refresh failed, keeping old snapshot: %s",
                    row.get("name"), exc,
                )
        if not (row.get("tools") or []):
            unavailable.append({
                "server_id": str(row["id"]),
                "server_name": row.get("name"),
                "error": row.get("last_error") or "never tested successfully",
            })
            continue
        for tool in row.get("tools") or []:
            name = tool.get("name")
            if not name:
                continue
            pin = (row.get("tool_pins") or {}).get(name) or {}
            if pin.get("status") == "changed":
                unavailable.append({
                    "server_id": str(row["id"]),
                    "server_name": row.get("name"),
                    "error": (
                        f"MCP tool '{name}' changed since approval and "
                        "is blocked until an admin re-approves it"
                    ),
                })
                continue
            tools.append({
                "id": f"mcp:{row['id']}:{name}",
                "slug": name,
                "name": f"{row.get('name')}: {name}",
                "description": tool.get("description") or f"MCP tool '{name}' on '{row.get('name')}'",
                "workspace_id": ws,
                "is_active": True,
                # MCP tool annotations (2025-03-26): readOnlyHint /
                # destructiveHint is how the guardrail knows whether
                # this tool changes state. Passed through untouched.
                "annotations": tool.get("annotations") or {},
                "schema_definition": {"parameters": tool.get("inputSchema") or {"type": "object", "properties": {}}},
                "parameters": {
                    "mcp_server_id": row["id"],
                    "mcp_tool_name": name,
                    "mcp_arg_policy": (row.get("tool_arg_policies") or {}).get(name),
                    "mcp_pin_hash": pin.get("hash"),
                },
            })
    return tools, unavailable
