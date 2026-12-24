"""Function design quality: one lint + metadata view for every tool.

A model only knows a tool through its name, description and input
schema, so those three are the product surface. This module scores
that surface the same way everywhere (REST, GraphQL, Tools page,
tool form preview) and derives the safety metadata the runtime
already enforces: read vs write, approval, egress, idempotency and
the visible retry policy. Nothing here executes a tool; it only
reads the stored definition, so it is safe on guest-visible rows
(auth config is never read).

Checks follow current provider guidance: verb-plus-object names,
descriptions that say what/when/when-not, every parameter typed and
described, enums instead of free text for closed sets,
additionalProperties false so invented fields fail fast, and errors
returned as data with a code and a retryable flag.
"""

import re

_VERBS = {
    "get", "list", "search", "find", "create", "update", "delete",
    "send", "fetch", "read", "write", "run", "check", "calculate",
    "convert", "extract", "summarize", "analyse", "analyze", "post",
    "upload", "download", "book", "cancel", "approve", "reject",
    "query", "lookup", "validate", "generate", "translate", "notify",
    "schedule", "open", "close", "add", "remove", "set", "move",
    "copy", "export", "import", "test", "ping", "count", "describe",
}
_VAGUE_NAMES = {"tool", "function", "api", "helper", "util", "do", "run", "search", "get"}
_PARAM_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_WHEN_RE = re.compile(r"\b(use|when|for|before|after|instead|do not|don't|avoid)\b", re.I)


def tool_parameters(tool: dict) -> dict:
    """Argument schema in either stored shape (mirrors agent_runtime)."""
    schema = tool.get("schema_definition") or {}
    if not isinstance(schema, dict):
        return {}
    wrapped = schema.get("parameters")
    if isinstance(wrapped, dict):
        return wrapped
    if schema.get("type") == "object" and isinstance(schema.get("properties"), dict):
        return schema
    return {}


def retry_policy(tool: dict, effective_max: int | None = None) -> dict:
    """The retry policy that will actually run, made visible.

    Writes never auto-retry (a timeout after commit would
    double-send), whatever the stored config says. Reads retry
    transient failures only, with exponential backoff, full jitter
    and Retry-After honoured, capped by max_backoff_seconds.
    """
    from app.services import guardrails

    cfg = (tool.get("parameters") or {}).get("retry_config") or tool.get("retry_config") or {}
    if not isinstance(cfg, dict):
        cfg = {}
    try:
        max_retries = int(cfg.get("max_retries", 1))
    except (TypeError, ValueError):
        max_retries = 1
    max_retries = max(0, min(max_retries, 5))
    try:
        backoff = float(cfg.get("backoff_seconds", 1.0))
    except (TypeError, ValueError):
        backoff = 1.0
    backoff = max(0.0, backoff)
    try:
        max_backoff = float(cfg.get("max_backoff_seconds", 30.0))
    except (TypeError, ValueError):
        max_backoff = 30.0
    max_backoff = max(backoff, max_backoff)
    is_write = guardrails.is_destructive_tool(tool)
    effective = 0 if is_write else (max_retries if effective_max is None else max(0, min(int(effective_max), 5)))
    return {
        "max_retries": effective,
        "configured_max_retries": max_retries,
        "backoff_seconds": backoff,
        "max_backoff_seconds": max_backoff,
        "jitter": "full",
        "honours_retry_after": True,
        "retryable": "transient only (429, 5xx, timeout, connection)",
        "never_retried": "writes, 4xx validation/auth errors",
        "summary": (
            "No auto-retry: writes are never resent automatically."
            if is_write
            else f"Up to {effective} retr{'y' if effective == 1 else 'ies'} on transient "
            f"errors, backoff {backoff:g}s doubling to {max_backoff:g}s max, "
            "full jitter, Retry-After honoured."
            if effective
            else "No auto-retry configured."
        ),
    }


def design_metadata(tool: dict) -> dict:
    """Safety metadata derived server-side, never from caller hints."""
    from app.services import guardrails

    destructive = guardrails.is_destructive_tool(tool)
    egress = guardrails.is_egress_tool(tool)
    needs, reason = guardrails.requires_approval(tool, None)
    params = tool_parameters(tool)
    properties = params.get("properties") or {}
    required = [r for r in (params.get("required") or []) if isinstance(r, str)]
    return {
        "access": "write" if destructive else "read",
        "destructive": destructive,
        "egress": egress,
        "approval": "required" if needs else "not required",
        "approval_reason": reason or None,
        # Writes carry a server idempotency key per run+tool+args;
        # reads are naturally idempotent.
        "idempotency": "server key per run, tool and arguments" if destructive else "read, safe to repeat",
        "parameter_count": len(properties),
        "required_parameters": required,
        "optional_parameters": [n for n in properties if n not in required],
        "strict_arguments": params.get("additionalProperties") is False,
        "retry": retry_policy(tool),
        "error_shape": "{ok: false, error, error_code, retryable, hint}",
    }


def _issue(severity: str, code: str, message: str, fix: str) -> dict:
    return {"severity": severity, "code": code, "message": message, "fix": fix}


def lint_tool_design(tool: dict, peers: list[dict] | None = None) -> dict:
    """Score one tool definition. Warnings never block saving; the
    structural schema errors stay in validate_tool_schema."""
    issues: list[dict] = []
    name = str(tool.get("name") or "")
    slug = str(tool.get("slug") or "")
    description = str(tool.get("description") or "").strip()
    params = tool_parameters(tool)
    properties = params.get("properties") or {}
    required = set(params.get("required") or [])

    words = [w for w in re.split(r"[-_\s]+", slug or name.lower()) if w]
    if not words or (len(words) == 1 and words[0] in _VAGUE_NAMES):
        issues.append(_issue(
            "warning", "vague_name",
            f"Name '{slug or name}' does not say what it acts on.",
            "Use a verb plus object, e.g. search_orders or send_invoice.",
        ))
    elif words[0] not in _VERBS:
        issues.append(_issue(
            "info", "name_not_verb_first",
            f"Name '{slug or name}' does not start with an action verb.",
            "Start with the action: get_, list_, search_, create_, send_.",
        ))
    if peers:
        mine = {w.rstrip("s") for w in words}
        for peer in peers:
            if peer is tool or str(peer.get("id") or "") == str(tool.get("id") or ""):
                continue
            peer_words = {
                w.rstrip("s")
                for w in re.split(r"[-_\s]+", str(peer.get("slug") or "").lower()) if w
            }
            if mine and peer_words and len(mine & peer_words) / max(len(mine | peer_words), 1) >= 0.8:
                issues.append(_issue(
                    "warning", "confusable_name",
                    f"Name is easy to confuse with '{peer.get('slug')}'.",
                    "Namespace or rename one so the model can tell them apart.",
                ))
                break

    if not description:
        issues.append(_issue(
            "error", "missing_description",
            "No description. The model picks tools from descriptions.",
            "Say what it does, when to use it, and when not to.",
        ))
    elif len(description) < 40:
        issues.append(_issue(
            "warning", "short_description",
            "Description is too short to guide tool choice.",
            "Aim for 2-3 sentences: what, when to use, what it returns.",
        ))
    elif not _WHEN_RE.search(description):
        issues.append(_issue(
            "info", "description_no_when",
            "Description does not say when to use this tool.",
            "Add a when-to-use (and when-not) line.",
        ))

    if not params:
        issues.append(_issue(
            "warning", "no_schema",
            "No typed argument schema; arguments are derived or free-form.",
            "Declare each argument with a type and description.",
        ))
    else:
        if params.get("additionalProperties") is not False and properties:
            issues.append(_issue(
                "info", "open_arguments",
                "Unknown arguments are accepted silently.",
                "Set additionalProperties to false so invented fields fail fast.",
            ))
        if len(properties) > 12:
            issues.append(_issue(
                "warning", "too_many_parameters",
                f"{len(properties)} parameters is a lot for one call.",
                "Split the tool or move rarely used options behind defaults.",
            ))
        for pname, prop in properties.items():
            if not isinstance(prop, dict):
                continue
            if not _PARAM_NAME_RE.match(str(pname)):
                issues.append(_issue(
                    "warning", "param_name_style",
                    f"Parameter '{pname}' is not snake_case.",
                    "Rename to snake_case, e.g. user_id not userId.",
                ))
            if not str(prop.get("description") or "").strip():
                issues.append(_issue(
                    "warning", "param_no_description",
                    f"Parameter '{pname}' has no description.",
                    "Describe its meaning, format and an example value.",
                ))
            ptype = prop.get("type")
            if ptype == "string" and pname.lower() in {"status", "mode", "type", "format", "sort", "order", "level", "priority"} and not prop.get("enum"):
                issues.append(_issue(
                    "info", "param_should_be_enum",
                    f"Parameter '{pname}' looks like a closed set but is free text.",
                    "Add an enum so invalid values are refused before the call.",
                ))
            if pname in required and "default" in prop:
                issues.append(_issue(
                    "info", "required_with_default",
                    f"Parameter '{pname}' is required but also has a default.",
                    "Pick one: required, or optional with a default.",
                ))

    metadata = design_metadata(tool)
    if metadata["destructive"] and not _WHEN_RE.search(description):
        issues.append(_issue(
            "warning", "write_no_caveat",
            "Write tool description carries no caveat about side effects.",
            "State what changes and that approval is required.",
        ))

    penalty = sum({"error": 25, "warning": 10, "info": 4}[i["severity"]] for i in issues)
    score = max(0, 100 - penalty)
    grade = "good" if score >= 85 else "ok" if score >= 65 else "needs work"
    return {
        "score": score,
        "grade": grade,
        "issues": issues,
        "metadata": metadata,
        "parameters": [
            {
                "name": pname,
                "type": (prop or {}).get("type") or "string",
                "required": pname in required,
                "description": (prop or {}).get("description") or "",
                "enum": (prop or {}).get("enum"),
                "default": (prop or {}).get("default"),
            }
            for pname, prop in properties.items()
            if isinstance(prop, dict)
        ],
    }


def classify_tool_error(result: dict) -> dict:
    """Standard error shape: code + retryable + an actionable hint.

    Existing result keys stay untouched; this only adds fields, so
    stored traces and model-facing results keep working.
    """
    if result.get("ok"):
        return result
    error = str(result.get("error") or "tool call failed")
    lowered = error.lower()
    match = re.search(r"HTTP (\d{3})", error)
    code_status = int(match.group(1)) if match else None
    if result.get("error_code"):
        code = str(result["error_code"])
    elif code_status == 429 or "rate limit" in lowered:
        code = "rate_limited"
    elif code_status in (401, 403) or "unauthorized" in lowered or "forbidden" in lowered:
        code = "auth_failed"
    elif code_status == 404 or "not found" in lowered:
        code = "not_found"
    elif code_status and code_status >= 500:
        code = "upstream_error"
    elif "timed out" in lowered or "timeout" in lowered:
        code = "timeout"
    elif "invalid" in lowered or "missing required" in lowered or "must be" in lowered:
        code = "invalid_arguments"
    elif "connection" in lowered or "connecterror" in lowered:
        code = "connection_failed"
    else:
        code = "tool_error"
    retryable = bool(result.get("retryable")) or code in {
        "rate_limited", "upstream_error", "timeout", "connection_failed",
    }
    hints = {
        "rate_limited": "Wait for the retry window, then call once. Do not loop.",
        "auth_failed": "Credentials are missing or rejected. Fix the connection, do not retry as-is.",
        "not_found": "Check the id or name against a list/search call first.",
        "upstream_error": "The upstream service failed. One retry may work; then report it.",
        "timeout": "The call timed out. Retry once only if the tool is a read.",
        "invalid_arguments": "Fix the arguments to match the schema, then call again.",
        "connection_failed": "Could not reach the service. Check the URL or server, then retry.",
        "tool_error": "Read the error, fix the cause, and only then call again.",
    }
    return {
        **result,
        "error": error,
        "error_code": code,
        "retryable": retryable,
        "hint": result.get("hint") or hints[code],
    }
