"""Built-in connectors: HTTP, GitHub, Slack, Telegram, Discord, Notion.

Handlers are thin, own-code wrappers over each provider's public API.
Fixed provider hosts are hardcoded https URLs; the generic HTTP
connector takes a user URL and therefore goes through the SSRF guard
on the first request and on every redirect hop.
"""

from __future__ import annotations

from urllib.parse import quote, urljoin, urlparse

from app.services.connectors.sdk import (
    AuthField,
    Connector,
    ConnectorAction,
    ConnectorContext,
    ConnectorError,
    clamp_int,
    http_json,
    http_request,
    prop,
    schema,
)
from app.services.ssrf_guard import SSRFBlockedError, check_url_allowed

# ─── Generic HTTP ──────────────────────────────────────────────────

_BLOCKED_REQUEST_HEADERS = {
    "host",
    "content-length",
    "connection",
    "transfer-encoding",
    "cookie",
}


async def _http_test(ctx: ConnectorContext) -> str:
    base_url = ctx.cred("base_url")
    if not base_url:
        return (
            "Connection saved. No base URL configured, so there is "
            "nothing to ping; run the request action to verify."
        )
    try:
        url = check_url_allowed(base_url, allow_private=False)
    except SSRFBlockedError as exc:
        raise ConnectorError(str(exc), status_code=400) from None
    headers = _http_auth_headers(ctx)
    response = await http_request(ctx, "GET", url, service="HTTP", headers=headers, pinned=True)
    return f"GET {urlparse(url).netloc} answered HTTP {response.status_code}"


def _http_auth_headers(ctx: ConnectorContext) -> dict:
    api_key = ctx.cred("api_key")
    if not api_key:
        return {}
    header = ctx.cred("auth_header") or "X-API-Key"
    if header.lower() in _BLOCKED_REQUEST_HEADERS:
        raise ConnectorError(
            f"Auth header '{header}' is not allowed", status_code=400
        )
    return {header: api_key}


async def _http_request_action(ctx: ConnectorContext, params: dict) -> dict:
    method = str(params.get("method") or "GET").upper()
    raw_url = str(params.get("url") or "").strip()
    if not raw_url and ctx.cred("base_url"):
        path = str(params.get("path") or "").strip()
        raw_url = urljoin(ctx.cred("base_url").rstrip("/") + "/", path.lstrip("/"))
    if not raw_url:
        raise ConnectorError(
            "request needs a 'url' param (or a base_url on the connection)",
            status_code=400,
        )
    if ctx.cred("api_key"):
        # A stored credential only ever goes to the configured
        # base_url origin. A model/caller URL on another origin
        # with the key attached is credential exfiltration.
        base_url = (ctx.cred("base_url") or "").strip()
        if not base_url:
            raise ConnectorError(
                "This connection has an API key but no base URL. Set a "
                "base URL so the key is bound to that origin, or remove "
                "the key for arbitrary URLs.",
                status_code=400,
            )
        if urlparse(raw_url).netloc.lower() != urlparse(base_url).netloc.lower() or (
            urlparse(raw_url).scheme.lower() != urlparse(base_url).scheme.lower()
        ):
            raise ConnectorError(
                "Refusing to send the stored API key to a different "
                "origin than the connection base URL.",
                status_code=400,
            )

    try:
        url = check_url_allowed(raw_url, allow_private=False)
    except SSRFBlockedError as exc:
        raise ConnectorError(str(exc), status_code=400) from None

    headers: dict[str, str] = {}
    for key, value in (params.get("headers") or {}).items():
        if str(key).lower() in _BLOCKED_REQUEST_HEADERS:
            raise ConnectorError(
                f"Header '{key}' is not allowed", status_code=400
            )
        headers[str(key)] = str(value)
    headers.update(_http_auth_headers(ctx))

    query = params.get("query") or None
    body = params.get("body")
    json_body = body if isinstance(body, (dict, list)) else None
    data = None

    # Redirects are followed manually so every hop re-runs the SSRF
    # guard and the credential header is dropped cross-host.
    for hop in range(4):
        response = await http_request(
            ctx,
            method,
            url,
            service="HTTP",
            headers=headers,
            params=query if hop == 0 else None,
            json_body=json_body if method not in ("GET", "HEAD") else None,
            data=data if method not in ("GET", "HEAD") else None,
            pinned=True,
        )
        location = response.headers.get("location")
        if response.status_code not in (301, 302, 303, 307, 308) or not location:
            break
        next_url = urljoin(url, location)
        try:
            next_url = check_url_allowed(next_url, allow_private=False)
        except SSRFBlockedError as exc:
            raise ConnectorError(str(exc), status_code=400) from None
        if urlparse(next_url).netloc != urlparse(url).netloc:
            auth_header = (ctx.cred("auth_header") or "X-API-Key").lower()
            headers = {
                k: v for k, v in headers.items() if k.lower() != auth_header
            }
        if response.status_code == 303:
            method, json_body, data = "GET", None, None
        url = next_url
    else:
        raise ConnectorError("Too many redirects (max 3)", status_code=502)

    text = response.text or ""
    try:
        parsed: object = response.json() if text.strip() else None
    except Exception:
        parsed = None
    result: dict = {
        "status_code": response.status_code,
        "url": ctx.redact(url),
        "headers": {
            k: v
            for k, v in response.headers.items()
            if k.lower() in ("content-type", "location", "x-request-id")
        },
    }
    if parsed is not None:
        result["body"] = parsed
    else:
        result["body"] = ctx.redact(text)[:20000]
        result["truncated"] = len(text) > 20000
    return result


HTTP_CONNECTOR = Connector(
    id="http",
    name="HTTP",
    description="Call any public HTTP API with an optional API key header.",
    category="developer",
    auth_type="api_key",
    auth_fields=(
        AuthField("api_key", "API key", "password", False,
                  "Optional. Sent as a header on every request."),
        AuthField("auth_header", "Auth header name", "text", False,
                  "Header for the API key. Default X-API-Key; use "
                  "Authorization if the API expects a bearer token."),
        AuthField("base_url", "Base URL", "text", False,
                  "Optional. Lets the request action take a path "
                  "instead of a full URL, and gives Test something "
                  "to ping."),
    ),
    actions=(
        ConnectorAction(
            name="request",
            description="Make one HTTP request to a public URL. "
            "Private, loopback and link-local targets are blocked.",
            params_schema=schema(
                {
                    "method": prop("string", "HTTP method",
                                   enum=["GET", "POST", "PUT", "PATCH",
                                         "DELETE", "HEAD"]),
                    "url": prop("string", "Full public URL to call"),
                    "path": prop("string", "Path joined onto the "
                                 "connection base_url (instead of url)"),
                    "query": prop("object", "Query string parameters"),
                    "headers": prop("object", "Extra request headers"),
                    "body": prop("object", "JSON request body"),
                }
            ),
            write=True,
            handler=_http_request_action,
        ),
    ),
    test_handler=_http_test,
)

# ─── GitHub ────────────────────────────────────────────────────────

_GITHUB_API = "https://api.github.com"


def _github_headers(ctx: ConnectorContext) -> dict:
    return {
        "Authorization": f"Bearer {ctx.require('token')}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _repo_path(params: dict) -> str:
    owner = str(params.get("owner") or "").strip()
    repo = str(params.get("repo") or "").strip()
    if not owner or not repo or "/" in owner or "/" in repo:
        raise ConnectorError(
            "Params 'owner' and 'repo' are required (no slashes)",
            status_code=400,
        )
    return f"/repos/{quote(owner, safe='')}/{quote(repo, safe='')}"


async def _github_test(ctx: ConnectorContext) -> str:
    data = await http_json(
        ctx, "GET", f"{_GITHUB_API}/user",
        service="GitHub", headers=_github_headers(ctx),
    )
    return f"Authenticated as {data.get('login') or 'unknown'}"


async def _github_list_repos(ctx: ConnectorContext, params: dict) -> dict:
    data = await http_json(
        ctx, "GET", f"{_GITHUB_API}/user/repos", service="GitHub",
        headers=_github_headers(ctx),
        params={
            "per_page": clamp_int(params.get("per_page"), 30, 1, 100),
            "sort": "updated",
            "visibility": params.get("visibility") or "all",
        },
    )
    repos = [
        {
            "full_name": r.get("full_name"),
            "private": r.get("private"),
            "description": r.get("description"),
            "html_url": r.get("html_url"),
            "default_branch": r.get("default_branch"),
            "updated_at": r.get("updated_at"),
        }
        for r in data if isinstance(r, dict)
    ]
    return {"repos": repos, "count": len(repos)}


async def _github_list_issues(ctx: ConnectorContext, params: dict) -> dict:
    data = await http_json(
        ctx, "GET", f"{_GITHUB_API}{_repo_path(params)}/issues",
        service="GitHub", headers=_github_headers(ctx),
        params={
            "state": params.get("state") or "open",
            "per_page": clamp_int(params.get("per_page"), 30, 1, 100),
        },
    )
    issues = [
        {
            "number": i.get("number"),
            "title": i.get("title"),
            "state": i.get("state"),
            "html_url": i.get("html_url"),
            "user": (i.get("user") or {}).get("login"),
            "labels": [label.get("name") for label in i.get("labels") or []
                       if isinstance(label, dict)],
            "is_pull_request": "pull_request" in i,
        }
        for i in data if isinstance(i, dict)
    ]
    return {"issues": issues, "count": len(issues)}


async def _github_create_issue(ctx: ConnectorContext, params: dict) -> dict:
    body: dict = {"title": params["title"]}
    if params.get("body"):
        body["body"] = params["body"]
    if params.get("labels"):
        body["labels"] = params["labels"]
    data = await http_json(
        ctx, "POST", f"{_GITHUB_API}{_repo_path(params)}/issues",
        service="GitHub", headers=_github_headers(ctx), json_body=body,
    )
    return {
        "number": data.get("number"),
        "title": data.get("title"),
        "state": data.get("state"),
        "html_url": data.get("html_url"),
    }


async def _github_get_repo(ctx: ConnectorContext, params: dict) -> dict:
    data = await http_json(
        ctx, "GET", f"{_GITHUB_API}{_repo_path(params)}",
        service="GitHub", headers=_github_headers(ctx),
    )
    return {
        "full_name": data.get("full_name"),
        "description": data.get("description"),
        "private": data.get("private"),
        "html_url": data.get("html_url"),
        "default_branch": data.get("default_branch"),
        "language": data.get("language"),
        "stargazers_count": data.get("stargazers_count"),
        "open_issues_count": data.get("open_issues_count"),
        "updated_at": data.get("updated_at"),
    }


_REPO_PROPS = {
    "owner": prop("string", "Repository owner (user or org)"),
    "repo": prop("string", "Repository name"),
}

GITHUB_CONNECTOR = Connector(
    id="github",
    name="GitHub",
    description="List repositories and issues, read repo metadata, "
    "and open issues with a personal access token.",
    category="developer",
    auth_type="token",
    auth_fields=(
        AuthField("token", "Personal access token", "password", True,
                  "Fine-grained or classic PAT with repo access."),
    ),
    actions=(
        ConnectorAction(
            "list_repos", "List repositories the token can access.",
            schema({
                "per_page": prop("integer", "Page size, 1-100"),
                "visibility": prop("string", "all, public or private",
                                   enum=["all", "public", "private"]),
            }),
            False, _github_list_repos,
        ),
        ConnectorAction(
            "list_issues", "List issues (and PRs) in a repository.",
            schema({
                **_REPO_PROPS,
                "state": prop("string", "open, closed or all",
                              enum=["open", "closed", "all"]),
                "per_page": prop("integer", "Page size, 1-100"),
            }, ["owner", "repo"]),
            False, _github_list_issues,
        ),
        ConnectorAction(
            "create_issue", "Open a new issue in a repository.",
            schema({
                **_REPO_PROPS,
                "title": prop("string", "Issue title"),
                "body": prop("string", "Issue body (Markdown)"),
                "labels": prop("array", "Label names",
                               items={"type": "string"}),
            }, ["owner", "repo", "title"]),
            True, _github_create_issue,
        ),
        ConnectorAction(
            "get_repo", "Get metadata for one repository.",
            schema(dict(_REPO_PROPS), ["owner", "repo"]),
            False, _github_get_repo,
        ),
    ),
    test_handler=_github_test,
)

# ─── Slack ─────────────────────────────────────────────────────────

_SLACK_API = "https://slack.com/api"


def _slack_headers(ctx: ConnectorContext) -> dict:
    return {
        "Authorization": f"Bearer {ctx.require('bot_token')}",
        "Content-Type": "application/json; charset=utf-8",
    }


async def _slack_call(ctx: ConnectorContext, method: str, api_method: str,
                      **kwargs) -> dict:
    data = await http_json(
        ctx, method, f"{_SLACK_API}/{api_method}", service="Slack",
        headers=_slack_headers(ctx), **kwargs,
    )
    if isinstance(data, dict) and data.get("ok") is False:
        raise ConnectorError(
            f"Slack {api_method} failed: {ctx.redact(data.get('error'))}",
            status_code=400,
        )
    return data if isinstance(data, dict) else {}


async def _slack_test(ctx: ConnectorContext) -> str:
    data = await _slack_call(ctx, "POST", "auth.test", json_body={})
    return f"Authenticated as {data.get('user') or 'bot'} in {data.get('team') or 'workspace'}"


async def _slack_list_channels(ctx: ConnectorContext, params: dict) -> dict:
    data = await _slack_call(
        ctx, "GET", "conversations.list",
        params={
            "types": "public_channel,private_channel",
            "limit": clamp_int(params.get("limit"), 100, 1, 200),
            "exclude_archived": "true",
        },
    )
    channels = [
        {
            "id": c.get("id"),
            "name": c.get("name"),
            "is_private": c.get("is_private"),
            "is_member": c.get("is_member"),
            "num_members": c.get("num_members"),
        }
        for c in data.get("channels") or [] if isinstance(c, dict)
    ]
    return {"channels": channels, "count": len(channels)}


async def _slack_post_message(ctx: ConnectorContext, params: dict) -> dict:
    data = await _slack_call(
        ctx, "POST", "chat.postMessage",
        json_body={"channel": params["channel"], "text": params["text"]},
    )
    return {
        "ok": True,
        "channel": data.get("channel"),
        "ts": data.get("ts"),
    }


SLACK_CONNECTOR = Connector(
    id="slack",
    name="Slack",
    description="List channels and post messages with a Slack bot token.",
    category="communication",
    auth_type="token",
    auth_fields=(
        AuthField("bot_token", "Bot token", "password", True,
                  "Bot user OAuth token (xoxb-...) with channels:read "
                  "and chat:write scopes."),
    ),
    actions=(
        ConnectorAction(
            "list_channels", "List public and private channels.",
            schema({"limit": prop("integer", "Max channels, 1-200")}),
            False, _slack_list_channels,
        ),
        ConnectorAction(
            "post_message", "Post a message to a channel.",
            schema({
                "channel": prop("string", "Channel ID (C...) or #name"),
                "text": prop("string", "Message text (mrkdwn)"),
            }, ["channel", "text"]),
            True, _slack_post_message,
        ),
    ),
    test_handler=_slack_test,
)

# ─── Telegram ──────────────────────────────────────────────────────


async def _telegram_call(ctx: ConnectorContext, method: str,
                         payload: dict | None = None) -> object:
    token = ctx.require("bot_token")
    data = await http_json(
        ctx, "POST", f"https://api.telegram.org/bot{token}/{method}",
        service="Telegram", json_body=payload or {},
    )
    if isinstance(data, dict) and data.get("ok") is False:
        raise ConnectorError(
            f"Telegram {method} failed: {ctx.redact(data.get('description'))}",
            status_code=int(data.get("error_code") or 400),
        )
    return data.get("result") if isinstance(data, dict) else data


async def _telegram_test(ctx: ConnectorContext) -> str:
    me = await _telegram_call(ctx, "getMe")
    username = me.get("username") if isinstance(me, dict) else None
    return f"Authenticated as @{username}" if username else "Bot token accepted"


async def _telegram_send_message(ctx: ConnectorContext, params: dict) -> dict:
    result = await _telegram_call(ctx, "sendMessage", {
        "chat_id": params["chat_id"],
        "text": params["text"],
    })
    if isinstance(result, dict):
        return {
            "message_id": result.get("message_id"),
            "chat_id": (result.get("chat") or {}).get("id"),
            "date": result.get("date"),
        }
    return {"result": result}


async def _telegram_get_updates(ctx: ConnectorContext, params: dict) -> dict:
    payload: dict = {"limit": clamp_int(params.get("limit"), 20, 1, 100),
                     "timeout": 0}
    if params.get("offset") is not None:
        payload["offset"] = params["offset"]
    result = await _telegram_call(ctx, "getUpdates", payload)
    updates = result if isinstance(result, list) else []
    return {"updates": updates, "count": len(updates)}


TELEGRAM_CONNECTOR = Connector(
    id="telegram",
    name="Telegram",
    description="Send messages and read updates with a Telegram bot token.",
    category="communication",
    auth_type="token",
    auth_fields=(
        AuthField("bot_token", "Bot token", "password", True,
                  "Token from @BotFather."),
    ),
    actions=(
        ConnectorAction(
            "send_message", "Send a message to a chat.",
            schema({
                "chat_id": prop("string", "Chat ID or @channelusername"),
                "text": prop("string", "Message text"),
            }, ["chat_id", "text"]),
            True, _telegram_send_message,
        ),
        ConnectorAction(
            "get_updates", "Read recent updates sent to the bot.",
            schema({
                "offset": prop("integer", "First update_id to return"),
                "limit": prop("integer", "Max updates, 1-100"),
            }),
            False, _telegram_get_updates,
        ),
    ),
    test_handler=_telegram_test,
)

# ─── Discord ───────────────────────────────────────────────────────

_DISCORD_API = "https://discord.com/api/v10"


def _discord_headers(ctx: ConnectorContext) -> dict:
    return {
        "Authorization": f"Bot {ctx.require('bot_token')}",
        "Content-Type": "application/json",
    }


async def _discord_test(ctx: ConnectorContext) -> str:
    data = await http_json(
        ctx, "GET", f"{_DISCORD_API}/users/@me", service="Discord",
        headers=_discord_headers(ctx),
    )
    return f"Authenticated as {data.get('username') or 'bot'}"


async def _discord_list_guilds(ctx: ConnectorContext, params: dict) -> dict:
    data = await http_json(
        ctx, "GET", f"{_DISCORD_API}/users/@me/guilds", service="Discord",
        headers=_discord_headers(ctx),
    )
    guilds = [
        {"id": g.get("id"), "name": g.get("name"), "owner": g.get("owner")}
        for g in data if isinstance(g, dict)
    ] if isinstance(data, list) else []
    return {"guilds": guilds, "count": len(guilds)}


async def _discord_send_message(ctx: ConnectorContext, params: dict) -> dict:
    channel_id = str(params["channel_id"]).strip()
    if not channel_id.isdigit():
        raise ConnectorError(
            "channel_id must be the numeric Discord channel ID",
            status_code=400,
        )
    data = await http_json(
        ctx, "POST", f"{_DISCORD_API}/channels/{channel_id}/messages",
        service="Discord", headers=_discord_headers(ctx),
        json_body={"content": params["content"][:2000]},
    )
    return {
        "id": data.get("id"),
        "channel_id": data.get("channel_id"),
        "timestamp": data.get("timestamp"),
    }


DISCORD_CONNECTOR = Connector(
    id="discord",
    name="Discord",
    description="List servers the bot is in and post messages to channels.",
    category="communication",
    auth_type="token",
    auth_fields=(
        AuthField("bot_token", "Bot token", "password", True,
                  "Bot token from the Discord developer portal. The "
                  "bot must be invited to the server first."),
    ),
    actions=(
        ConnectorAction(
            "list_guilds", "List servers (guilds) the bot belongs to.",
            schema({}), False, _discord_list_guilds,
        ),
        ConnectorAction(
            "send_message", "Post a message to a channel by ID.",
            schema({
                "channel_id": prop("string", "Numeric channel ID"),
                "content": prop("string", "Message text (max 2000 chars)"),
            }, ["channel_id", "content"]),
            True, _discord_send_message,
        ),
    ),
    test_handler=_discord_test,
)

# ─── Notion ────────────────────────────────────────────────────────

_NOTION_API = "https://api.notion.com/v1"


def _notion_headers(ctx: ConnectorContext) -> dict:
    return {
        "Authorization": f"Bearer {ctx.require('token')}",
        "Notion-Version": "2022-06-28",
        "Content-Type": "application/json",
    }


def _notion_title(page: dict) -> str:
    properties = page.get("properties") or {}
    for value in properties.values():
        if isinstance(value, dict) and value.get("type") == "title":
            parts = value.get("title") or []
            return "".join(p.get("plain_text") or "" for p in parts
                           if isinstance(p, dict))
    title = page.get("title")
    if isinstance(title, list):
        return "".join(p.get("plain_text") or "" for p in title
                       if isinstance(p, dict))
    return ""


async def _notion_test(ctx: ConnectorContext) -> str:
    data = await http_json(
        ctx, "GET", f"{_NOTION_API}/users/me", service="Notion",
        headers=_notion_headers(ctx),
    )
    name = data.get("name") or (data.get("bot") or {}).get("owner", {}).get("type")
    return f"Authenticated as {name}" if name else "Integration token accepted"


async def _notion_search(ctx: ConnectorContext, params: dict) -> dict:
    body: dict = {"page_size": clamp_int(params.get("page_size"), 20, 1, 100)}
    if params.get("query"):
        body["query"] = params["query"]
    data = await http_json(
        ctx, "POST", f"{_NOTION_API}/search", service="Notion",
        headers=_notion_headers(ctx), json_body=body,
    )
    results = [
        {
            "id": item.get("id"),
            "object": item.get("object"),
            "title": _notion_title(item),
            "url": item.get("url"),
            "last_edited_time": item.get("last_edited_time"),
        }
        for item in data.get("results") or [] if isinstance(item, dict)
    ]
    return {"results": results, "count": len(results),
            "has_more": bool(data.get("has_more"))}


async def _notion_create_page(ctx: ConnectorContext, params: dict) -> dict:
    parent_id = str(params["parent_id"]).strip()
    parent_type = params.get("parent_type") or "page"
    title = params["title"]
    if parent_type == "database":
        parent = {"database_id": parent_id}
        title_property = params.get("title_property") or "Name"
        properties = {
            title_property: {
                "title": [{"type": "text", "text": {"content": title}}]
            }
        }
    else:
        parent = {"page_id": parent_id}
        properties = {
            "title": [{"type": "text", "text": {"content": title}}]
        }
    body: dict = {"parent": parent, "properties": properties}
    content = str(params.get("content") or "").strip()
    if content:
        body["children"] = [
            {
                "object": "block",
                "type": "paragraph",
                "paragraph": {
                    "rich_text": [
                        {"type": "text", "text": {"content": content[:2000]}}
                    ]
                },
            }
        ]
    data = await http_json(
        ctx, "POST", f"{_NOTION_API}/pages", service="Notion",
        headers=_notion_headers(ctx), json_body=body,
    )
    return {"id": data.get("id"), "url": data.get("url"),
            "object": data.get("object")}


NOTION_CONNECTOR = Connector(
    id="notion",
    name="Notion",
    description="Search pages and databases, and create pages with an "
    "internal integration token.",
    category="productivity",
    auth_type="token",
    auth_fields=(
        AuthField("token", "Integration token", "password", True,
                  "Internal integration secret (ntn_... / secret_...). "
                  "Share the target pages with the integration."),
    ),
    actions=(
        ConnectorAction(
            "search", "Search pages and databases shared with the integration.",
            schema({
                "query": prop("string", "Title search text"),
                "page_size": prop("integer", "Page size, 1-100"),
            }),
            False, _notion_search,
        ),
        ConnectorAction(
            "create_page", "Create a page under a parent page or database.",
            schema({
                "parent_id": prop("string", "Parent page or database ID"),
                "parent_type": prop("string", "page or database",
                                    enum=["page", "database"]),
                "title": prop("string", "New page title"),
                "content": prop("string", "Optional first paragraph"),
                "title_property": prop(
                    "string",
                    "Database title property name (database parents, "
                    "default Name)"),
            }, ["parent_id", "title"]),
            True, _notion_create_page,
        ),
    ),
    test_handler=_notion_test,
)

# ─── WhatsApp (Meta Cloud API) ─────────────────────────────────────
# Official route only: no linked-device/session scraping. Sends are
# write actions, so the approval gate parks them in agent runs and
# the direct execute path refuses them. Outside the 24h customer
# window Meta requires an approved template; send_text failing there
# is Meta saying so, surfaced as-is, never faked.

def _whatsapp_base(ctx: ConnectorContext) -> str:
    from app.core.config import settings

    version = ctx.cred("graph_api_version") or settings.WHATSAPP_GRAPH_API_VERSION or "v21.0"
    phone_number_id = ctx.require("phone_number_id")
    if not phone_number_id.isdigit():
        raise ConnectorError("phone_number_id must be the numeric Meta phone number ID.", status_code=400)
    return f"https://graph.facebook.com/{version}/{phone_number_id}"


def _whatsapp_headers(ctx: ConnectorContext) -> dict:
    return {"Authorization": f"Bearer {ctx.require('access_token')}"}


async def _whatsapp_test(ctx: ConnectorContext) -> str:
    data = await http_json(
        ctx, "GET", _whatsapp_base(ctx), service="WhatsApp",
        headers=_whatsapp_headers(ctx),
        params={"fields": "display_phone_number,verified_name,quality_rating"},
    )
    number = data.get("display_phone_number") if isinstance(data, dict) else None
    name = data.get("verified_name") if isinstance(data, dict) else None
    if number:
        return f"Connected as {name or 'WhatsApp'} ({number})"
    return "Meta accepted the access token for this phone number ID."


def _whatsapp_recipient(params: dict) -> str:
    to = str(params.get("to") or "").strip().lstrip("+").replace(" ", "").replace("-", "")
    if not to.isdigit() or not (7 <= len(to) <= 15):
        raise ConnectorError(
            "Recipient 'to' must be a phone number in international format, digits only (for example 919876543210).",
            status_code=400,
        )
    return to


async def _whatsapp_send_text(ctx: ConnectorContext, params: dict) -> dict:
    data = await http_json(
        ctx, "POST", f"{_whatsapp_base(ctx)}/messages", service="WhatsApp",
        headers=_whatsapp_headers(ctx),
        json_body={
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": _whatsapp_recipient(params),
            "type": "text",
            "text": {"preview_url": bool(params.get("preview_url")), "body": params["text"][:4096]},
        },
    )
    messages = data.get("messages") if isinstance(data, dict) else None
    first = messages[0] if messages else {}
    return {"ok": True, "message_id": first.get("id"), "to": _whatsapp_recipient(params)}


async def _whatsapp_send_template(ctx: ConnectorContext, params: dict) -> dict:
    template: dict = {
        "name": params["template_name"],
        "language": {"code": params.get("language_code") or "en_US"},
    }
    body_params = params.get("body_params") or []
    if body_params:
        template["components"] = [{
            "type": "body",
            "parameters": [{"type": "text", "text": str(v)} for v in body_params],
        }]
    data = await http_json(
        ctx, "POST", f"{_whatsapp_base(ctx)}/messages", service="WhatsApp",
        headers=_whatsapp_headers(ctx),
        json_body={
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": _whatsapp_recipient(params),
            "type": "template",
            "template": template,
        },
    )
    messages = data.get("messages") if isinstance(data, dict) else None
    first = messages[0] if messages else {}
    return {"ok": True, "message_id": first.get("id"),
            "template": params["template_name"], "to": _whatsapp_recipient(params)}


WHATSAPP_CONNECTOR = Connector(
    id="whatsapp",
    name="WhatsApp",
    description="Send WhatsApp messages through the official Meta Cloud API. "
    "Text inside the 24 hour customer window, approved templates outside it. "
    "Webhook events are signature checked and deduped. "
    "Sends are approval-gated: an agent must get approval before a "
    "message goes out.",
    category="communication",
    auth_type="token",
    auth_fields=(
        AuthField("phone_number_id", "Phone number ID", "text", True,
                  "Numeric ID from Meta WhatsApp Manager, not the phone number itself."),
        AuthField("access_token", "Access token", "password", True,
                  "Meta system user token with whatsapp_business_messaging. Stored encrypted, never shown again."),
        AuthField("app_secret", "App secret", "password", False,
                  "Meta app secret, verifies webhook signatures. Required to receive events."),
        AuthField("webhook_verify_token", "Webhook verify token", "password", False,
                  "Any string you choose; paste the same value in Meta webhook setup."),
        AuthField("graph_api_version", "Graph API version", "text", False,
                  "Optional, default v21.0."),
    ),
    actions=(
        ConnectorAction(
            "send_text", "Send a text message (24 hour customer window).",
            schema({
                "to": prop("string", "Recipient, international digits, for example 919876543210"),
                "text": prop("string", "Message text"),
                "preview_url": prop("boolean", "Show link previews"),
            }, ["to", "text"]),
            True, _whatsapp_send_text,
        ),
        ConnectorAction(
            "send_template", "Send an approved template message.",
            schema({
                "to": prop("string", "Recipient, international digits"),
                "template_name": prop("string", "Approved template name"),
                "language_code": prop("string", "Template language, default en_US"),
                "body_params": prop("array", "Template body parameters in order"),
            }, ["to", "template_name"]),
            True, _whatsapp_send_template,
        ),
    ),
    test_handler=_whatsapp_test,
)

CONNECTORS = [
    HTTP_CONNECTOR,
    GITHUB_CONNECTOR,
    SLACK_CONNECTOR,
    TELEGRAM_CONNECTOR,
    DISCORD_CONNECTOR,
    NOTION_CONNECTOR,
    WHATSAPP_CONNECTOR,
]
