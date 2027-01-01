"""Tool Registry service - tool CRUD, execution tracking (Firestore-backed).

T16 (G28): a tool's ``auth_config`` is Fernet-encrypted at rest with
the same key and the same ``secret_service`` encrypt/decrypt helpers
the custom-MCP path uses, so there is one key resolution story and
one rotation story. Stored rows carry ``encrypted_auth_config`` and
no plaintext ``auth_config``; every read returns a copy with the
config decrypted for use. Rows written before T16 still carry a
plain ``auth_config``: the first read re-encrypts the row in the
store and logs once, so there is no migration downtime. The vault
key provider stays a seam: it replaces the Fernet key source inside
``key_provider``/``secret_service`` only, never here.
"""

import copy
import json
import logging
import uuid

from pydantic import ValidationError

from app.core.collections import AGENTS, TOOL_EXECUTIONS, TOOLS
from app.core.db import AnyDB, now_iso, stamp
from app.schemas.tool import ToolCreate, ToolResponse, ToolUpdate
from app.services import secret_service

logger = logging.getLogger(__name__)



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


# ─── auth_config encryption (T16/G28) ─────────────────────────────
# Same Fernet key and helpers as the custom-MCP path
# (custom_mcp_service._encrypt_blob): secret_service.encrypt_value /
# decrypt_value, which resolve the key through key_provider. The day
# the vault provider is implemented it replaces the key source in one
# place and both paths follow.


def _encrypt_auth_config(auth_config: dict | None) -> str | None:
    if not auth_config:
        return None
    return secret_service.encrypt_value(json.dumps(auth_config))


def _decrypt_auth_config(blob: str | None) -> dict | None:
    if not blob:
        return None
    try:
        parsed = json.loads(secret_service.decrypt_value(blob))
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        logger.warning(
            "Stored tool auth_config could not be decrypted; treating as empty"
        )
        return {}


def _stored_auth_config(row: dict) -> dict | None:
    """Decrypted auth_config for a stored row, either shape.

    Encrypted rows carry ``encrypted_auth_config``; legacy rows written
    before T16 carry a plain ``auth_config`` dict.
    """
    if row.get("encrypted_auth_config"):
        return _decrypt_auth_config(row.get("encrypted_auth_config"))
    value = row.get("auth_config")
    return dict(value) if isinstance(value, dict) else None


def _with_decrypted_auth_config(row: dict) -> dict:
    """Copy of a stored row with auth_config decrypted for use.

    The copy keeps the row's class (``AttrDict``): the API layer uses
    attribute access (``tool.workspace_id``) on these rows, and a plain
    ``dict(row)`` copy would break that. The stored row itself is
    never mutated by a read.
    """
    out = copy.copy(row)
    out["auth_config"] = _stored_auth_config(row)
    out.pop("encrypted_auth_config", None)
    return out


def _prepare_row_for_storage(row: dict) -> dict:
    """Rewrite a tool row into its stored shape, in place.

    Any plaintext ``auth_config`` on the row is encrypted into
    ``encrypted_auth_config`` and removed, so no write path in this
    module can persist a secret in the clear. Call before every
    ``db.set``/``db.add`` of a tool row.
    """
    if "auth_config" in row:
        value = row.pop("auth_config")
        row["encrypted_auth_config"] = _encrypt_auth_config(value)
    return row


def _maybe_migrate_plain_auth_config(db: AnyDB, row: dict) -> None:
    """Re-encrypt a legacy plain auth_config row on first read.

    Read plain, write encrypted, log once: after the write the row no
    longer carries a plain config, so a later read has nothing to do.
    """
    if not isinstance(row.get("auth_config"), dict):
        return
    if row.get("encrypted_auth_config"):
        return
    stored = _prepare_row_for_storage(dict(row))
    db.set(TOOLS, str(row["id"]), stored)
    logger.info(
        "Re-encrypted plain auth_config for tool %s on first read",
        row.get("slug") or row.get("id"),
    )


# ─── Secret-ref validation at bind time (T16/G29) ─────────────────


def collect_secret_refs(value) -> list[str]:
    """Slugs referenced as {{secrets.NAME}} anywhere in a value.

    Walks dicts and lists, so refs in ``parameters``, nested
    ``parameters.headers``, and ``auth_config`` are all found.
    """
    refs: list[str] = []
    if isinstance(value, str):
        refs.extend(secret_service.find_secret_refs(value))
    elif isinstance(value, dict):
        for item in value.values():
            refs.extend(collect_secret_refs(item))
    elif isinstance(value, list):
        for item in value:
            refs.extend(collect_secret_refs(item))
    return refs


async def validate_secret_refs(
    db: AnyDB,
    workspace_id: str | None,
    parameters: dict | None,
    auth_config: dict | None,
) -> None:
    """Refuse a bind whose {{secrets.NAME}} names a missing secret.

    A global tool has no workspace to check against, so its refs are
    left for run-time resolution, as before. At run time the existing
    graceful failure stays: a deleted secret fails the tool call, not
    the run.
    """
    if not workspace_id:
        return
    seen: list[str] = []
    for slug in collect_secret_refs(parameters) + collect_secret_refs(auth_config):
        if slug not in seen:
            seen.append(slug)
    for slug in seen:
        if not await secret_service.secret_exists(db, str(workspace_id), slug):
            raise ToolError(
                f"Secret '{slug}' not found in this workspace. Add it on the "
                "Secrets page, or remove the reference."
            )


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


RESERVED_PARAMETER_KEYS = {
    "connector_id", "connector_connection_id", "connector_action",
    "connector_write",
}


def _reject_reserved(tool_in, server_managed: bool) -> None:
    """User-created tools cannot forge server classification.

    Connector binding keys and builtin identity are set by the
    server (connector connect, demo seed). A user tool claiming
    them could reclassify a write action as a read, or pose as a
    builtin, and slip the approval gate.
    """
    if server_managed:
        return
    params = getattr(tool_in, "parameters", None) or {}
    forged = sorted(RESERVED_PARAMETER_KEYS & set(params.keys()))
    if forged:
        raise ToolError(
            f"Parameter(s) {', '.join(forged)} are set by the server "
            "when a connector is connected and cannot be set on a tool."
        )
    _raw_type = getattr(tool_in, "tool_type", "") or ""
    tool_type = str(getattr(_raw_type, "value", _raw_type))
    if tool_type == "connector":
        raise ToolError("Connector tools are created by the server.")
    if tool_type == "builtin" or str(getattr(tool_in, "source", "") or "") == "builtin":
        # A workspace admin may register a known builtin (the
        # calculator and friends); write builtins still hit the
        # approval gate by slug. Unknown builtin identity is
        # forged classification and refused.
        from app.services.builtin_tools import _BUILTIN_SLUGS

        slug = str(getattr(tool_in, "slug", "") or "")
        if not any(slug == b or slug.startswith(b + "-") for b in _BUILTIN_SLUGS):
            raise ToolError("Builtin and connector tools are created by the server.")


async def create_tool(
    db: AnyDB, tool_in: ToolCreate, workspace_id: str | None = None,
    server_managed: bool = True,
) -> dict:
    """Create a new tool.

    Direct service calls are server code (seed, connector sync).
    User entry points (REST workspace tools, GraphQL) pass
    server_managed=False, which refuses forged builtin/connector
    classification and reserved parameter keys.

    The argument schema is validated here, at registration, not at call
    time: a bad schema is refused with a clear error instead of failing
    mid-run when the model tries to call the tool.
    """
    from app.services.agent_runtime import validate_tool_schema

    if workspace_id and not server_managed:
        from app.services import hosted_service

        hosted_service.check_creation_cap(db, str(workspace_id), "tools")
    _reject_reserved(tool_in, server_managed)
    if str(getattr(tool_in.tool_type, "value", tool_in.tool_type)) == "python":
        from app.services import sandbox_service

        if tool_in.is_public and not server_managed:
            raise ToolError("Python code tools cannot be public. Keep them in your workspace.")
        try:
            tool_in.parameters = sandbox_service.validate_python_tool_params(
                tool_in.parameters
            )
        except sandbox_service.SandboxError as exc:
            raise ToolError(exc.message, status_code=exc.status_code)
    schema_problems = validate_tool_schema({"schema_definition": tool_in.schema_definition})
    if schema_problems:
        raise ToolError("Invalid tool schema: " + "; ".join(schema_problems))
    # Bind-time secret check (G29): a ref to a missing secret is a 400
    # now, not a failed tool call at run time.
    await validate_secret_refs(
        db, workspace_id, tool_in.parameters, tool_in.auth_config
    )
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
        "encrypted_auth_config": _encrypt_auth_config(tool_in.auth_config),
        "is_public": tool_in.is_public,
        "is_active": True,
        "version": 1,
        "tags": tool_in.tags,
    })
    db.add(TOOLS, tool)
    try:
        from app.services import read_cache

        read_cache.clear_read_cache()
    except Exception:
        pass
    return _with_decrypted_auth_config(tool)


# ─── Config status + duplicate (#495) ────────────────────────────────
# A tool that cannot run until someone wires a webhook or a key used
# to look identical to a ready tool in the list and only errored on
# run. The status is derived from the stored row alone (never secret
# values), so REST, GraphQL and the Tools page agree. The one
# workspace-secret case (web search keys) is annotated by the
# workspace list, which has the db; see list_workspace_tools.

_SECRET_KEY_PARTS = (
    "api_key", "apikey", "token", "password", "secret", "credential",
    "authorization", "private_key", "webhook_url", "client_secret",
    "access_key",
)


def _is_secret_key(key: object) -> bool:
    name = str(key or "").lower().replace("-", "_")
    return any(part in name for part in _SECRET_KEY_PARTS) or name in {
        "value", "key", "auth", "bearer",
    }


def scrub_secret_values(value):
    """Deep copy with secret-looking values dropped (#495).

    Duplicating a tool must not clone its credentials: a copy that
    silently posts to the same Slack webhook or calls an API with
    the same key is a surprise, not a variant. Non-secret config
    (header name, scheme, channel, method, url template) rides
    along so the copy is one paste away from working. Secret refs
    (``{{secrets.NAME}}``) under non-secret keys stay: they name a
    workspace secret, they do not carry its value.
    """
    if isinstance(value, dict):
        return {
            k: scrub_secret_values(v)
            for k, v in value.items()
            if not _is_secret_key(k)
        }
    if isinstance(value, list):
        return [scrub_secret_values(v) for v in value]
    return copy.deepcopy(value)


def tool_config_status(row: dict) -> tuple[str, str | None]:
    """("configured", None) or ("not_configured", hint) for one row.

    Row-only derivation: slack-notify without a webhook_url, an
    auth_type with no stored credential, and an http/webhook tool
    with no source URL cannot run, and the list should say so
    instead of waiting for a failed run. A preset status on the row
    (annotated by a list that checked workspace secrets) wins.
    """
    preset = row.get("config_status")
    if preset in ("configured", "not_configured"):
        return preset, row.get("config_hint")
    slug = str(row.get("slug") or "")
    params = row.get("parameters") or {}
    if slug == "slack-notify" or slug.startswith("slack-notify-"):
        if not str(params.get("webhook_url") or "").strip():
            return "not_configured", (
                "Set webhook_url on the tool to wire it up."
            )
    auth_type = str(row.get("auth_type") or "none").lower()
    if auth_type != "none" and not (
        row.get("auth_config") or row.get("encrypted_auth_config")
    ):
        return "not_configured", (
            f"Add the {auth_type} credential before this tool can run."
        )
    tool_type = str(row.get("tool_type") or "")
    if tool_type in ("http", "webhook"):
        if not str(row.get("source") or "").strip() and not str(
            params.get("url_template") or ""
        ).strip():
            return "not_configured", "Set the endpoint URL before this tool can run."
    return "configured", None


async def duplicate_tool(
    db: AnyDB, tool: dict, workspace_id: str
) -> dict:
    """One-click copy of a tool into a workspace (#495).

    Same landing rules as duplicate agent/workflow: the copy is
    workspace-scoped, never public, and lands disabled so it cannot
    run until the owner reviews it. Secret values are stripped
    (auth_config and secret-looking parameters such as a Slack
    webhook_url); non-secret config copies. Connector tools are
    refused: their binding is server-managed and a copy would
    clone a live connection, so disconnect/reconnect is the path.
    """
    if str(tool.get("tool_type") or "") == "connector":
        raise ToolError(
            "Connector tools cannot be duplicated. Connect the "
            "connector again from the Connectors page instead."
        )
    parameters = scrub_secret_values(tool.get("parameters") or None)
    if isinstance(parameters, dict):
        for key in RESERVED_PARAMETER_KEYS:
            parameters.pop(key, None)
    auth_config = scrub_secret_values(tool.get("auth_config") or None)
    if isinstance(auth_config, dict) and not auth_config:
        auth_config = None
    schema_problems = []
    from app.services.agent_runtime import validate_tool_schema

    schema_problems = validate_tool_schema(
        {"schema_definition": tool.get("schema_definition")}
    )
    if schema_problems:
        raise ToolError("Invalid tool schema: " + "; ".join(schema_problems))
    await validate_secret_refs(db, workspace_id, parameters, auth_config)
    if str(tool.get("tool_type") or "") == "python":
        from app.services import sandbox_service

        try:
            parameters = sandbox_service.validate_python_tool_params(parameters)
        except sandbox_service.SandboxError as exc:
            raise ToolError(exc.message, status_code=exc.status_code)
    base_slug = str(tool.get("slug") or "tool")[:110].rstrip("-") or "tool"
    taken = {
        str(r.get("slug") or "")
        for r in db.query(TOOLS)
        if not r.get("deleted_at")
        and (
            str(r.get("workspace_id") or "") == str(workspace_id)
            or r.get("is_public")
        )
    }
    slug = f"{base_slug}-copy"
    n = 2
    while slug in taken:
        slug = f"{base_slug}-copy-{n}"
        n += 1
    name = f"{tool.get('name') or 'Tool'} (copy)"[:256]
    row = stamp({
        "workspace_id": str(workspace_id),
        "name": name,
        "slug": slug,
        "description": tool.get("description"),
        "tool_type": str(tool.get("tool_type") or "custom"),
        "source": tool.get("source"),
        "schema_definition": copy.deepcopy(tool.get("schema_definition")),
        "parameters": parameters,
        "retry_config": copy.deepcopy(tool.get("retry_config")),
        "auth_type": str(tool.get("auth_type") or "none"),
        "encrypted_auth_config": _encrypt_auth_config(auth_config),
        "is_public": False,
        "is_active": False,
        "version": 1,
        "tags": copy.deepcopy(tool.get("tags")),
    })
    db.add(TOOLS, row)
    try:
        from app.services import read_cache

        read_cache.clear_read_cache()
    except Exception:
        pass
    return _with_decrypted_auth_config(row)


async def get_tool_by_id(db: AnyDB, tool_id: str) -> dict | None:
    """Get a tool by ID.

    Returns a copy with auth_config decrypted for use; a legacy plain
    row is re-encrypted in the store on this first read.
    """
    tool = db.get(TOOLS, str(tool_id))
    if tool is None or tool.get("deleted_at"):
        return None
    _maybe_migrate_plain_auth_config(db, tool)
    return _with_decrypted_auth_config(tool)


async def get_tool_by_slug(db: AnyDB, slug: str) -> dict | None:
    """Get a tool by slug."""
    for row in db.query(TOOLS, "slug", slug):
        if not row.get("deleted_at"):
            _maybe_migrate_plain_auth_config(db, row)
            return _with_decrypted_auth_config(row)
    return None


async def list_workspace_tools(
    db: AnyDB, workspace_id: str, page: int = 1, page_size: int = 50,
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
    page_rows = rows[start : start + page_size]
    for row in page_rows:
        _maybe_migrate_plain_auth_config(db, row)
    out = [_with_decrypted_auth_config(r) for r in page_rows]
    # Web search/extract read provider keys from workspace Secrets
    # (#495): without one they only error on run, so the list labels
    # them Not configured. Checked once per list, names only.
    if any(str(r.get("slug") or "") in ("web-search", "web-extract") for r in out):
        has_key = await secret_service.secret_exists(
            db, str(workspace_id), "TAVILY_API_KEY"
        ) or await secret_service.secret_exists(
            db, str(workspace_id), "EXA_API_KEY"
        )
        if not has_key:
            for r in out:
                if str(r.get("slug") or "") in ("web-search", "web-extract"):
                    r["config_status"] = "not_configured"
                    r["config_hint"] = (
                        "Add a TAVILY_API_KEY or EXA_API_KEY secret "
                        "on the Secrets page."
                    )
    return out, total


async def count_workspace_tools(db: AnyDB, workspace_id: str) -> int:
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
    db: AnyDB, page: int = 1, page_size: int = 50,
    include_inactive: bool = False,
) -> tuple[list[dict], int]:
    """List all public/builtin tools.

    ``include_inactive`` mirrors the workspace list: a disabled
    public tool stays hidden by default, but the Tools page "Show
    disabled" toggle needs it back so it can be re-enabled.
    """
    rows = [
        r for r in db.query(TOOLS)
        if r.get("is_public")
        and (include_inactive or r.get("is_active"))
        and not r.get("deleted_at")
        and is_valid_tool_row(r)
    ]
    rows.sort(key=lambda r: r.get("name") or "")
    total = len(rows)
    start = (page - 1) * page_size
    page_rows = rows[start : start + page_size]
    for row in page_rows:
        _maybe_migrate_plain_auth_config(db, row)
    return [_with_decrypted_auth_config(r) for r in page_rows], total


async def update_tool(
    db: AnyDB, tool: dict, tool_in: ToolUpdate, server_managed: bool = True
) -> dict:
    """Update a tool. User entry points pass server_managed=False:
    reserved classification keys keep their stored values and a
    tool cannot be reclassified as builtin/connector by editing."""
    update_data = tool_in.model_dump(exclude_unset=True)
    if not server_managed:
        new_type = update_data.get("tool_type")
        new_type = getattr(new_type, "value", new_type)
        if new_type == "connector" and new_type != tool.get("tool_type"):
            raise ToolError("Connector tools are created by the server.")
        if (new_type == "builtin" or update_data.get("source") == "builtin") and tool.get("tool_type") != "builtin":
            from app.services.builtin_tools import _BUILTIN_SLUGS

            slug = str(update_data.get("slug") or tool.get("slug") or "")
            if not any(slug == b or slug.startswith(b + "-") for b in _BUILTIN_SLUGS):
                raise ToolError("Builtin and connector tools are created by the server.")
        if isinstance(update_data.get("parameters"), dict):
            params = dict(update_data["parameters"])
            existing = tool.get("parameters") or {}
            for key in RESERVED_PARAMETER_KEYS:
                params.pop(key, None)
                if key in existing:
                    params[key] = existing[key]
            update_data["parameters"] = params
    # Blank auth on edit keeps the saved config (it is never sent
    # to the browser to prefill). Clearing is explicit: auth_type
    # none drops it.
    if update_data.get("auth_config") is None and "auth_config" in update_data:
        new_type = update_data.get("auth_type")
        new_type = getattr(new_type, "value", new_type)
        if new_type == "none":
            pass  # explicit clear
        elif tool.get("auth_config"):
            update_data.pop("auth_config")

    if "schema_definition" in update_data:
        from app.services.agent_runtime import validate_tool_schema

        schema_problems = validate_tool_schema({"schema_definition": update_data["schema_definition"]})
        if schema_problems:
            raise ToolError("Invalid tool schema: " + "; ".join(schema_problems))

    if "parameters" in update_data or "auth_config" in update_data:
        # Validate the merged config, not just the patch: a ref added
        # in this update, or an old ref whose secret has since been
        # deleted, is a 400 now (G29).
        merged_parameters = update_data.get("parameters", tool.get("parameters"))
        merged_auth = update_data.get("auth_config", tool.get("auth_config"))
        await validate_secret_refs(db, tool.get("workspace_id"), merged_parameters, merged_auth)

    merged_type = update_data.get("tool_type", tool.get("tool_type"))
    merged_type = getattr(merged_type, "value", merged_type)
    if str(merged_type or "") == "python" and (
        "parameters" in update_data or "tool_type" in update_data
    ):
        from app.services import sandbox_service

        try:
            update_data["parameters"] = sandbox_service.validate_python_tool_params(
                update_data.get("parameters", tool.get("parameters"))
            )
        except sandbox_service.SandboxError as exc:
            raise ToolError(exc.message, status_code=exc.status_code)
    if "tool_type" in update_data and update_data["tool_type"] is not None:
        update_data["tool_type"] = getattr(
            update_data["tool_type"], "value", update_data["tool_type"]
        )
    config_fields = {"schema_definition", "parameters", "auth_config", "retry_config"}
    if config_fields & set(update_data.keys()):
        tool["version"] = (tool.get("version") or 1) + 1

    for field, value in update_data.items():
        if field == "auth_type" and value is not None:
            value = value.value if hasattr(value, "value") else value
        tool[field] = value

    stored = _prepare_row_for_storage(dict(tool))
    db.set(TOOLS, tool["id"], stored)
    return _with_decrypted_auth_config(tool)


async def delete_tool(db: AnyDB, tool: dict) -> None:
    """Soft-delete a tool and prune it from every agent binding.

    A deleted tool left in agent tool_ids failed the next run with a
    stale-id error and stayed invisible in the UI. Pruning here covers
    REST, GraphQL and connector disconnect in one place. Public tools
    can be bound from any workspace, so the prune scans all agents;
    a workspace tool only scans its own workspace.
    """
    tool["deleted_at"] = now_iso()
    tool["is_active"] = False
    stored = _prepare_row_for_storage(dict(tool))
    db.set(TOOLS, tool["id"], stored)
    if tool.get("is_public"):
        agents = db.query(AGENTS)
    elif tool.get("workspace_id"):
        agents = db.query(AGENTS, "workspace_id", str(tool["workspace_id"]))
    else:
        agents = []
    for agent in agents:
        tool_ids = agent.get("tool_ids") or []
        if str(tool["id"]) in [str(t) for t in tool_ids]:
            agent["tool_ids"] = [t for t in tool_ids if str(t) != str(tool["id"])]
            agent["updated_at"] = now_iso()
            db.set(AGENTS, agent["id"], agent)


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


def repair_public_tool_rows(db: AnyDB, dry_run: bool = True) -> dict:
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
                db.set(TOOLS, row["id"], _prepare_row_for_storage(row))
            report["deactivated"] += 1
        else:
            entry["action"] = "repaired"
            entry["new_id"] = fixed["id"]
            if not dry_run:
                if fixed["id"] != row.get("id"):
                    db.delete(TOOLS, str(row.get("id")))
                db.set(TOOLS, fixed["id"], _prepare_row_for_storage(fixed))
            report["repaired"] += 1
        report["rows"].append(entry)
    return report


# ─── Tool Execution ─────────────────────────────────


async def create_tool_execution(
    db: AnyDB,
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
    db: AnyDB,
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
    db: AnyDB,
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
    db: AnyDB, tool_id: str, page: int = 1, page_size: int = 50
) -> tuple[list[dict], int]:
    """List executions for a tool."""
    rows = db.query(TOOL_EXECUTIONS, "tool_id", str(tool_id))
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    total = len(rows)
    start = (page - 1) * page_size
    return rows[start : start + page_size], total
