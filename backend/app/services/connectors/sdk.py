"""Connector SDK: manifest dataclasses, registry, execution context.

A connector is a manifest (id, auth fields, actions) plus one async
handler per action and one async test handler. Handlers receive a
:class:`ConnectorContext` carrying the decrypted credentials for one
connection; credentials exist only in memory for the duration of the
call and are redacted out of every error message before it leaves
this layer.

Everything here is written against the providers' public APIs. No
third-party connector source is used.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

import httpx

logger = logging.getLogger(__name__)

#: Seam for tests: replace with a fake transport factory.
_async_client_factory = httpx.AsyncClient

#: Default per-request timeout for connector HTTP calls, seconds.
DEFAULT_TIMEOUT_SECONDS = 30.0
#: Cap on upstream error detail carried back to the caller.
_MAX_ERROR_DETAIL = 500


class ConnectorError(Exception):
    """One connector failure, mapped for the API / tool layers.

    ``status_code`` is the HTTP status the REST layer should use when
    the failure is the caller's fault (bad params, unknown action);
    upstream failures are reported as ``ok: false`` results instead.
    ``retryable`` marks transient failures (429, 5xx, transport) so
    the tool runner may retry read actions. Write actions are created
    with retries disabled, so a retryable write never double-sends.
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 502,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.retryable = retryable


@dataclass(frozen=True)
class AuthField:
    """One credential field the connect form renders."""

    key: str
    label: str
    type: str = "password"  # password | text
    required: bool = True
    help: str = ""

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "label": self.label,
            "type": self.type,
            "required": self.required,
            "help": self.help,
        }


@dataclass(frozen=True)
class ConnectorAction:
    """One callable action on a connector."""

    name: str
    description: str
    params_schema: dict
    write: bool
    handler: Callable[["ConnectorContext", dict], Awaitable[Any]]

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "params_schema": self.params_schema,
            "write": self.write,
        }


@dataclass(frozen=True)
class Connector:
    """A connector manifest plus its handlers."""

    id: str
    name: str
    description: str
    category: str
    auth_type: str  # token | api_key | oauth2 | connection_string
    auth_fields: tuple[AuthField, ...]
    actions: tuple[ConnectorAction, ...]
    test_handler: Callable[["ConnectorContext"], Awaitable[str]]

    def action(self, name: str) -> ConnectorAction | None:
        return next((a for a in self.actions if a.name == name), None)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "category": self.category,
            "auth_type": self.auth_type,
            "auth_fields": [f.to_dict() for f in self.auth_fields],
            "actions": [a.to_dict() for a in self.actions],
        }


class ConnectorRegistry:
    """Closed registry of the connectors this build ships."""

    def __init__(self, connectors: list[Connector]) -> None:
        self._by_id: dict[str, Connector] = {}
        for connector in connectors:
            if connector.id in self._by_id:
                raise ValueError(f"Duplicate connector id '{connector.id}'")
            names = [a.name for a in connector.actions]
            if len(names) != len(set(names)):
                raise ValueError(f"Connector '{connector.id}' has duplicate actions")
            self._by_id[connector.id] = connector

    def all(self) -> list[Connector]:
        return list(self._by_id.values())

    def get(self, connector_id: str) -> Connector | None:
        return self._by_id.get(str(connector_id or ""))


# ─── Redaction ─────────────────────────────────────────────────────

_BEARER_RE = re.compile(r"(?i)\b(bearer|bot)\s+[A-Za-z0-9._~+/=-]{8,}")
_DSN_PASSWORD_RE = re.compile(r"(?i)(://[^:/@\s]+:)[^@/\s]+(@)")


def redact_text(text: Any, secrets: list[str] | None = None) -> str:
    """Mask credential values and credential-shaped substrings."""
    out = str(text or "")
    for secret in secrets or []:
        if secret and len(secret) >= 4:
            out = out.replace(secret, "[redacted]")
    out = _BEARER_RE.sub(r"\1 [redacted]", out)
    out = _DSN_PASSWORD_RE.sub(r"\1[redacted]\2", out)
    return out


def sanitize(value: Any) -> Any:
    """Make an upstream result JSON-safe (dates, decimals, bytes)."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, dict):
        return {str(k): sanitize(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitize(v) for v in value]
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", errors="replace")
    # datetime, date, Decimal, UUID and friends: string form keeps the
    # value readable and exact (Decimal especially).
    return str(value)


# ─── Execution context ─────────────────────────────────────────────


@dataclass
class ConnectorContext:
    """Decrypted credentials + call metadata for one invocation."""

    connector_id: str
    connection_id: str
    workspace_id: str
    credentials: dict = field(default_factory=dict)

    def cred(self, key: str, default: str = "") -> str:
        value = self.credentials.get(key)
        return str(value).strip() if value is not None else default

    def require(self, key: str) -> str:
        value = self.cred(key)
        if not value:
            raise ConnectorError(
                f"Connection is missing the '{key}' credential; reconnect it.",
                status_code=400,
            )
        return value

    def redact(self, text: Any) -> str:
        secrets = [str(v) for v in self.credentials.values() if v]
        return redact_text(text, secrets)


# ─── Param validation ──────────────────────────────────────────────

_JSON_TYPES: dict[str, type | tuple[type, ...]] = {
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "object": dict,
    "array": list,
}


def validate_params(action: ConnectorAction, params: dict | None) -> dict:
    """Validate action params against the action's JSON schema subset.

    Supports required, property types and string enums, and rejects
    unknown params (every shipped schema sets additionalProperties
    false). Raises ConnectorError(400) listing every problem.
    """
    params = params or {}
    if not isinstance(params, dict):
        raise ConnectorError("Action params must be a JSON object", status_code=400)
    schema = action.params_schema or {}
    properties = schema.get("properties") or {}
    problems: list[str] = []
    for name in schema.get("required") or []:
        if name not in params or params[name] is None or params[name] == "":
            problems.append(f"missing required param '{name}'")
    for name, value in params.items():
        prop = properties.get(name)
        if prop is None:
            if schema.get("additionalProperties") is False:
                problems.append(f"unknown param '{name}'")
            continue
        if value is None:
            continue
        expected = prop.get("type")
        want = _JSON_TYPES.get(expected or "")
        if want is not None:
            if expected in ("integer", "number") and isinstance(value, bool):
                problems.append(f"param '{name}' must be {expected}")
            elif not isinstance(value, want):
                problems.append(f"param '{name}' must be {expected}")
        enum = prop.get("enum")
        if enum and value not in enum:
            problems.append(f"param '{name}' must be one of {enum}")
    if problems:
        raise ConnectorError(
            "Invalid action params: " + "; ".join(problems), status_code=400
        )
    return params


def schema(properties: dict, required: list[str] | None = None) -> dict:
    """Build one action params schema (closed object)."""
    out: dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        out["required"] = required
    return out


def prop(type_: str, description: str, **extra: Any) -> dict:
    out = {"type": type_, "description": description}
    out.update(extra)
    return out


def clamp_int(value: Any, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(number, high))


# ─── HTTP helper ───────────────────────────────────────────────────


def _error_detail(ctx: ConnectorContext, response: httpx.Response) -> str:
    detail = ""
    try:
        body = response.json()
    except Exception:
        body = None
    if isinstance(body, dict):
        for key in ("message", "error", "description", "detail"):
            value = body.get(key)
            if isinstance(value, str) and value:
                detail = value
                break
            if isinstance(value, dict) and value.get("message"):
                detail = str(value["message"])
                break
    if not detail:
        detail = (response.text or "").strip()
    return ctx.redact(detail)[:_MAX_ERROR_DETAIL]


async def http_request(
    ctx: ConnectorContext,
    method: str,
    url: str,
    *,
    service: str,
    headers: dict | None = None,
    params: dict | None = None,
    json_body: Any = None,
    data: dict | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    follow_redirects: bool = False,
    pinned: bool = False,
) -> httpx.Response:
    """One HTTP call with timeout + transport error mapping.

    Returns the raw response for 2xx/3xx; raises ConnectorError for
    4xx/5xx and transport failures. The URL is never put in an error
    message: some providers (Telegram) carry the token in the path.
    """
    clean_params = {
        k: v for k, v in (params or {}).items() if v is not None and v != ""
    } or None
    extensions = None
    if pinned:
        # User-supplied URL: connect to the exact IP the SSRF guard
        # checked, Host/SNI keep the typed hostname.
        from app.services.ssrf_guard import pinned_target

        target = pinned_target(url, allow_private=False)
        url = target.url
        headers = {**(headers or {}), **target.headers}
        extensions = target.extensions or None
    try:
        # Pinned calls must not ride an env proxy: the proxy would
        # re-resolve the hostname and undo the SSRF pin (#495).
        # Fixed provider endpoints keep env proxy support.
        async with _async_client_factory(
            timeout=timeout, follow_redirects=follow_redirects,
            trust_env=not pinned,
        ) as client:
            request_kwargs = {}
            if extensions:
                request_kwargs["extensions"] = extensions
            response = await client.request(
                method,
                url,
                headers=headers or None,
                params=clean_params,
                json=json_body,
                data=data,
                **request_kwargs,
            )
    except httpx.TimeoutException:
        raise ConnectorError(
            f"{service} request timed out after {int(timeout)}s",
            status_code=504,
            retryable=True,
        ) from None
    except httpx.HTTPError as exc:
        raise ConnectorError(
            ctx.redact(f"{service} request failed: {exc.__class__.__name__}"),
            status_code=502,
            retryable=True,
        ) from None
    if response.status_code >= 400:
        detail = _error_detail(ctx, response)
        raise ConnectorError(
            f"{service} returned HTTP {response.status_code}"
            + (f": {detail}" if detail else ""),
            status_code=response.status_code,
            retryable=response.status_code == 429 or response.status_code >= 500,
        )
    return response


async def http_json(
    ctx: ConnectorContext,
    method: str,
    url: str,
    *,
    service: str,
    **kwargs: Any,
) -> Any:
    """http_request + JSON body (empty body becomes {})."""
    response = await http_request(ctx, method, url, service=service, **kwargs)
    if not (response.text or "").strip():
        return {}
    try:
        return response.json()
    except Exception:
        return {"raw": ctx.redact(response.text)[:4000]}
