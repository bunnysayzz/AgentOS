"""Google (OAuth refresh token) and Postgres (read-only) connectors.

Google: the workspace supplies its own OAuth client id/secret plus a
refresh token; the backend exchanges it for a short-lived access
token per call and never stores the access token. Scopes are whatever
the refresh token was granted (Gmail / Calendar / Drive / Sheets).

Postgres: one connection string, queries enforced read-only in code
(single SELECT/WITH...SELECT statement, write keywords rejected,
read-only transaction, statement timeout, row cap) on top of whatever
privileges the supplied database user has. Use a read-only DB user.
"""

from __future__ import annotations

import asyncio
import base64
import ipaddress
import re
from datetime import datetime, timezone
from email.message import EmailMessage
from urllib.parse import quote, unquote, urlparse

from app.services.connectors.sdk import (
    AuthField,
    Connector,
    ConnectorAction,
    ConnectorContext,
    ConnectorError,
    clamp_int,
    http_json,
    prop,
    sanitize,
    schema,
)

# ─── Google ────────────────────────────────────────────────────────

_GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
_GMAIL_API = "https://gmail.googleapis.com/gmail/v1/users/me"
_CALENDAR_API = "https://www.googleapis.com/calendar/v3/calendars"
_DRIVE_API = "https://www.googleapis.com/drive/v3/files"
_SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets"


async def _google_access_token(ctx: ConnectorContext) -> str:
    data = await http_json(
        ctx, "POST", _GOOGLE_TOKEN_URL, service="Google OAuth",
        data={
            "grant_type": "refresh_token",
            "client_id": ctx.require("client_id"),
            "client_secret": ctx.require("client_secret"),
            "refresh_token": ctx.require("refresh_token"),
        },
    )
    token = data.get("access_token") if isinstance(data, dict) else None
    if not token:
        raise ConnectorError(
            "Google OAuth token refresh returned no access token; "
            "check the client id, secret and refresh token.",
            status_code=401,
        )
    return str(token)


async def _google_headers(ctx: ConnectorContext) -> dict:
    return {"Authorization": f"Bearer {await _google_access_token(ctx)}"}


async def _google_test(ctx: ConnectorContext) -> str:
    await _google_access_token(ctx)
    return "OAuth refresh token accepted; access token issued"


async def _gmail_list(ctx: ConnectorContext, params: dict) -> dict:
    headers = await _google_headers(ctx)
    max_results = clamp_int(params.get("max_results"), 5, 1, 20)
    data = await http_json(
        ctx, "GET", f"{_GMAIL_API}/messages", service="Gmail",
        headers=headers,
        params={"q": params.get("query"), "maxResults": max_results},
    )
    stubs = data.get("messages") or [] if isinstance(data, dict) else []
    messages = []
    for stub in stubs[:max_results]:
        message_id = stub.get("id") if isinstance(stub, dict) else None
        if not message_id:
            continue
        detail = await http_json(
            ctx, "GET", f"{_GMAIL_API}/messages/{quote(str(message_id), safe='')}",
            service="Gmail", headers=headers,
            params={"format": "metadata"},
        )
        header_map = {
            h.get("name", "").lower(): h.get("value")
            for h in (detail.get("payload") or {}).get("headers") or []
            if isinstance(h, dict)
        }
        messages.append({
            "id": detail.get("id"),
            "thread_id": detail.get("threadId"),
            "subject": header_map.get("subject"),
            "from": header_map.get("from"),
            "date": header_map.get("date"),
            "snippet": detail.get("snippet"),
        })
    return {
        "messages": messages,
        "count": len(messages),
        "result_size_estimate": data.get("resultSizeEstimate")
        if isinstance(data, dict) else None,
    }


async def _gmail_send(ctx: ConnectorContext, params: dict) -> dict:
    message = EmailMessage()
    message["To"] = params["to"]
    message["Subject"] = params["subject"]
    if params.get("cc"):
        message["Cc"] = params["cc"]
    message.set_content(params["body"])
    raw = base64.urlsafe_b64encode(message.as_bytes()).decode()
    data = await http_json(
        ctx, "POST", f"{_GMAIL_API}/messages/send", service="Gmail",
        headers=await _google_headers(ctx), json_body={"raw": raw},
    )
    return {"id": data.get("id"), "thread_id": data.get("threadId")}


def _calendar_id(params: dict) -> str:
    return quote(str(params.get("calendar_id") or "primary"), safe="")


async def _calendar_list_events(ctx: ConnectorContext, params: dict) -> dict:
    time_min = params.get("time_min") or datetime.now(timezone.utc).isoformat()
    data = await http_json(
        ctx, "GET", f"{_CALENDAR_API}/{_calendar_id(params)}/events",
        service="Google Calendar", headers=await _google_headers(ctx),
        params={
            "timeMin": time_min,
            "timeMax": params.get("time_max"),
            "maxResults": clamp_int(params.get("max_results"), 10, 1, 100),
            "singleEvents": "true",
            "orderBy": "startTime",
        },
    )
    events = [
        {
            "id": e.get("id"),
            "summary": e.get("summary"),
            "start": e.get("start"),
            "end": e.get("end"),
            "location": e.get("location"),
            "html_link": e.get("htmlLink"),
            "status": e.get("status"),
        }
        for e in data.get("items") or [] if isinstance(e, dict)
    ]
    return {"events": events, "count": len(events)}


async def _calendar_create_event(ctx: ConnectorContext, params: dict) -> dict:
    body: dict = {
        "summary": params["summary"],
        "start": {"dateTime": params["start"]},
        "end": {"dateTime": params["end"]},
    }
    if params.get("description"):
        body["description"] = params["description"]
    if params.get("location"):
        body["location"] = params["location"]
    if params.get("attendees"):
        body["attendees"] = [{"email": email} for email in params["attendees"]]
    data = await http_json(
        ctx, "POST", f"{_CALENDAR_API}/{_calendar_id(params)}/events",
        service="Google Calendar", headers=await _google_headers(ctx),
        json_body=body,
    )
    return {
        "id": data.get("id"),
        "summary": data.get("summary"),
        "start": data.get("start"),
        "end": data.get("end"),
        "html_link": data.get("htmlLink"),
    }


async def _drive_list_files(ctx: ConnectorContext, params: dict) -> dict:
    data = await http_json(
        ctx, "GET", _DRIVE_API, service="Google Drive",
        headers=await _google_headers(ctx),
        params={
            "q": params.get("query"),
            "pageSize": clamp_int(params.get("page_size"), 20, 1, 100),
            "fields": "files(id,name,mimeType,modifiedTime,size,webViewLink)",
            "orderBy": "modifiedTime desc",
        },
    )
    files = data.get("files") or [] if isinstance(data, dict) else []
    return {"files": files, "count": len(files)}


async def _sheets_read(ctx: ConnectorContext, params: dict) -> dict:
    spreadsheet_id = quote(str(params["spreadsheet_id"]).strip(), safe="")
    range_name = quote(str(params.get("range") or "A1:Z100"), safe="")
    data = await http_json(
        ctx, "GET", f"{_SHEETS_API}/{spreadsheet_id}/values/{range_name}",
        service="Google Sheets", headers=await _google_headers(ctx),
    )
    values = data.get("values") or [] if isinstance(data, dict) else []
    return {"range": data.get("range"), "values": values,
            "row_count": len(values)}


GOOGLE_CONNECTOR = Connector(
    id="google",
    name="Google",
    description="Gmail, Calendar, Drive and Sheets through your own "
    "Google OAuth client and refresh token.",
    category="productivity",
    auth_type="oauth2",
    auth_fields=(
        AuthField("client_id", "OAuth client ID", "text", True,
                  "From your Google Cloud OAuth client."),
        AuthField("client_secret", "OAuth client secret", "password", True,
                  "From the same OAuth client."),
        AuthField("refresh_token", "Refresh token", "password", True,
                  "Granted for the Gmail / Calendar / Drive / Sheets "
                  "scopes you want the actions to use."),
    ),
    actions=(
        ConnectorAction(
            "gmail_list", "List recent Gmail messages matching a query.",
            schema({
                "query": prop("string", "Gmail search query"),
                "max_results": prop("integer", "Max messages, 1-20"),
            }),
            False, _gmail_list,
        ),
        ConnectorAction(
            "gmail_send", "Send an email from the connected account.",
            schema({
                "to": prop("string", "Recipient address"),
                "subject": prop("string", "Subject line"),
                "body": prop("string", "Plain-text body"),
                "cc": prop("string", "Optional CC address"),
            }, ["to", "subject", "body"]),
            True, _gmail_send,
        ),
        ConnectorAction(
            "calendar_list_events", "List upcoming calendar events.",
            schema({
                "calendar_id": prop("string", "Calendar ID, default primary"),
                "time_min": prop("string", "ISO start bound, default now"),
                "time_max": prop("string", "Optional ISO end bound"),
                "max_results": prop("integer", "Max events, 1-100"),
            }),
            False, _calendar_list_events,
        ),
        ConnectorAction(
            "calendar_create_event", "Create a calendar event.",
            schema({
                "calendar_id": prop("string", "Calendar ID, default primary"),
                "summary": prop("string", "Event title"),
                "start": prop("string", "ISO start dateTime with offset"),
                "end": prop("string", "ISO end dateTime with offset"),
                "description": prop("string", "Optional description"),
                "location": prop("string", "Optional location"),
                "attendees": prop("array", "Attendee email addresses",
                                  items={"type": "string"}),
            }, ["summary", "start", "end"]),
            True, _calendar_create_event,
        ),
        ConnectorAction(
            "drive_list_files", "List Drive files, newest first.",
            schema({
                "query": prop("string",
                              "Drive query, e.g. name contains 'report'"),
                "page_size": prop("integer", "Page size, 1-100"),
            }),
            False, _drive_list_files,
        ),
        ConnectorAction(
            "sheets_read", "Read a range of cells from a spreadsheet.",
            schema({
                "spreadsheet_id": prop("string", "Spreadsheet ID"),
                "range": prop("string", "A1 range, default A1:Z100"),
            }, ["spreadsheet_id"]),
            False, _sheets_read,
        ),
    ),
    test_handler=_google_test,
)

# ─── Postgres (read-only) ──────────────────────────────────────────

_WRITE_KEYWORDS = {
    "insert", "update", "delete", "merge", "into", "copy", "call",
    "do", "create", "alter", "drop", "truncate", "grant", "revoke",
    "vacuum", "reindex", "cluster", "comment", "lock", "refresh",
    "listen", "notify", "prepare", "execute", "deallocate",
    "checkpoint", "discard", "reset", "set",
}
_DANGEROUS_FUNCTIONS = {
    "pg_sleep", "pg_read_file", "pg_read_binary_file", "pg_ls_dir",
    "pg_stat_file", "lo_import", "lo_export", "dblink", "pg_terminate_backend",
    "pg_cancel_backend", "set_config",
}
_WORD_RE = re.compile(r"[a-z_][a-z0-9_]*")


def _strip_sql_literals(sql: str) -> str:
    """Blank out string/identifier literals for keyword scanning.

    Dollar-quoted strings are rejected outright by the caller: they
    are rare in ad-hoc read queries and complicate the scan.
    """
    out: list[str] = []
    i = 0
    while i < len(sql):
        char = sql[i]
        if char in ("'", '"'):
            quote_char = char
            i += 1
            while i < len(sql):
                if sql[i] == quote_char:
                    if sql[i + 1:i + 2] == quote_char:
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            out.append("''" if quote_char == "'" else '""')
            continue
        out.append(char)
        i += 1
    return "".join(out)


def validate_read_only_sql(sql: str) -> str:
    """Return the cleaned single read-only statement or raise 400."""
    text = str(sql or "").strip()
    if not text:
        raise ConnectorError("query param 'sql' is required", status_code=400)
    if "--" in text or "/*" in text or "$$" in text:
        raise ConnectorError(
            "SQL comments and dollar-quoting are not allowed in "
            "connector queries", status_code=400,
        )
    if text.endswith(";"):
        text = text[:-1].strip()
    scanned = _strip_sql_literals(text)
    if ";" in scanned:
        raise ConnectorError(
            "Only one SQL statement per query is allowed", status_code=400
        )
    words = _WORD_RE.findall(scanned.lower())
    if not words or words[0] not in ("select", "with"):
        raise ConnectorError(
            "Only SELECT queries are allowed (read-only connector)",
            status_code=400,
        )
    if words[0] == "with" and "select" not in words:
        raise ConnectorError(
            "WITH queries must end in a SELECT", status_code=400
        )
    bad = sorted({w for w in words if w in _WRITE_KEYWORDS})
    if bad:
        raise ConnectorError(
            f"Read-only connector rejected write keyword(s): {', '.join(bad)}",
            status_code=400,
        )
    bad_fns = sorted({w for w in words if w in _DANGEROUS_FUNCTIONS})
    if bad_fns:
        raise ConnectorError(
            f"Function(s) not allowed in connector queries: "
            f"{', '.join(bad_fns)}", status_code=400,
        )
    return text


def _postgres_host(connection_string: str) -> str:
    text = connection_string.strip()
    if "://" in text:
        parsed = urlparse(text)
        if parsed.scheme not in ("postgres", "postgresql"):
            raise ConnectorError(
                "Connection string must start with postgresql://",
                status_code=400,
            )
        return unquote(parsed.hostname or "")
    match = re.search(r"(?:^|\s)host=([^\s]+)", text)
    return match.group(1).strip("'\"") if match else ""


def _check_postgres_host(ctx: ConnectorContext, connection_string: str) -> None:
    """Block loopback/private literal hosts and unix sockets.

    Hostnames are not resolved here (the DB driver does that); a
    hostname that resolves into the private network is an operator
    decision, documented in docs/CONNECTORS.md. Literal private IPs
    and localhost are never a legitimate hosted target.
    """
    host = _postgres_host(connection_string)
    if not host:
        raise ConnectorError(
            "Connection string must include a host", status_code=400
        )
    if host.startswith("/"):
        raise ConnectorError(
            "Unix-socket Postgres hosts are not supported; use TCP",
            status_code=400,
        )
    if host.lower() == "localhost" or host.lower().endswith(".localhost"):
        raise ConnectorError(
            "localhost Postgres targets are blocked", status_code=400
        )
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return
    if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast:
        raise ConnectorError(
            "Private, loopback and link-local Postgres hosts are blocked",
            status_code=400,
        )


def _run_postgres_query(
    ctx: ConnectorContext, sql: str, params: list, limit: int
) -> dict:
    """Blocking psycopg call; run via asyncio.to_thread."""
    connection_string = ctx.require("connection_string")
    _check_postgres_host(ctx, connection_string)
    try:
        import psycopg
    except ImportError:
        raise ConnectorError(
            "psycopg is not installed on this deployment", status_code=500
        ) from None
    try:
        with psycopg.connect(
            connection_string, connect_timeout=10, autocommit=False
        ) as conn:
            conn.set_read_only(True)
            with conn.cursor() as cursor:
                cursor.execute("SET LOCAL statement_timeout = '15s'")
                cursor.execute(sql, tuple(params) if params else None)
                columns = [d[0] for d in cursor.description or []]
                fetched = cursor.fetchmany(limit + 1)
            conn.rollback()
    except ConnectorError:
        raise
    except Exception as exc:  # driver errors carry host/user detail
        raise ConnectorError(
            ctx.redact(f"Postgres query failed: {exc}")[:500],
            status_code=502,
        ) from None
    truncated = len(fetched) > limit
    rows = [
        {columns[i]: sanitize(value) for i, value in enumerate(row)}
        for row in fetched[:limit]
    ]
    return {"columns": columns, "rows": rows, "row_count": len(rows),
            "truncated": truncated}


async def _postgres_test(ctx: ConnectorContext) -> str:
    await asyncio.to_thread(
        _run_postgres_query, ctx, "SELECT 1 AS ok", [], 1
    )
    return "Connected; read-only SELECT succeeded"


async def _postgres_query(ctx: ConnectorContext, params: dict) -> dict:
    sql = validate_read_only_sql(str(params.get("sql") or ""))
    values = params.get("params") or []
    if not isinstance(values, list):
        raise ConnectorError("Param 'params' must be an array", status_code=400)
    limit = clamp_int(params.get("limit"), 100, 1, 1000)
    return await asyncio.to_thread(_run_postgres_query, ctx, sql, values, limit)


async def _postgres_list_tables(ctx: ConnectorContext, params: dict) -> dict:
    sql = (
        "SELECT table_schema, table_name, table_type "
        "FROM information_schema.tables "
        "WHERE table_schema NOT IN ('pg_catalog', 'information_schema')"
    )
    values: list = []
    if params.get("schema"):
        sql += " AND table_schema = %s"
        values.append(str(params["schema"]))
    sql += " ORDER BY table_schema, table_name"
    result = await asyncio.to_thread(
        _run_postgres_query, ctx, sql, values, 1000
    )
    return {"tables": result["rows"], "count": result["row_count"],
            "truncated": result["truncated"]}


POSTGRES_CONNECTOR = Connector(
    id="postgres",
    name="Postgres",
    description="Run read-only SELECT queries and list tables on a "
    "Postgres database.",
    category="data",
    auth_type="connection_string",
    auth_fields=(
        AuthField("connection_string", "Connection string", "password", True,
                  "postgresql://user:password@host:5432/database - "
                  "use a read-only database user."),
    ),
    actions=(
        ConnectorAction(
            "query", "Run one read-only SELECT query.",
            schema({
                "sql": prop("string",
                            "Single SELECT statement; %s placeholders "
                            "bind from params"),
                "params": prop("array", "Values for %s placeholders"),
                "limit": prop("integer", "Max rows returned, 1-1000"),
            }, ["sql"]),
            False, _postgres_query,
        ),
        ConnectorAction(
            "list_tables", "List tables and views in the database.",
            schema({
                "schema": prop("string", "Optional schema filter"),
            }),
            False, _postgres_list_tables,
        ),
    ),
    test_handler=_postgres_test,
)

CONNECTORS = [GOOGLE_CONNECTOR, POSTGRES_CONNECTOR]
