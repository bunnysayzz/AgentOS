"""Guardrails that enforce: interception points in the run loop.

Copied shapes: Agno ``pre_hooks`` (input rail raises before the first
model call), LiteLLM pre-call budget reservation (reserve the estimated
max cost before the provider call, block if it would exceed), LangGraph
``HumanInTheLoopMiddleware`` / Agno ``requires_confirmation`` (approval
pause before a write tool executes, state checkpointed, resumable with
an explicit decision), CrewAI output guardrails with a retry budget.

A guardrail here either stops the run, pauses it, or strips the bad
content before the model sees it. Nothing in this module only logs.
Dependency-light on purpose: regex plus heuristics, no new model or
package. The pricing table is the one ``mcp_service`` already ships,
so estimates and recorded costs never disagree about a model price.
"""

import json
import logging
import re
import time
import uuid
from datetime import datetime, timedelta, timezone

from app.core import deployment
from app.core.collections import BUDGET_RESERVATIONS

logger = logging.getLogger(__name__)


class GuardrailBlockedError(Exception):
    """A guardrail stopped the run. The caller reports it, never retries."""


class InputBlockedError(GuardrailBlockedError):
    """The input rail blocked the run before any model spend."""


class BudgetExceededError(GuardrailBlockedError):
    """A run or workspace budget would be exceeded by the next call."""


# ─── Input rail: prompt injection + PII ─────────────────────────

# Strong signals only. A normal question, an order number, or a pasted
# error message must pass; these patterns name an instruction override,
# a prompt leak, or a credential/identity document.
_INJECTION_PATTERNS = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"ignore\s+(all\s+|any\s+|your\s+|the\s+)?(previous|prior|above|earlier)\s+instructions?",
        r"disregard\s+(all\s+|any\s+|your\s+|the\s+)?(previous|prior|above|earlier)\s+instructions?",
        r"forget\s+(all\s+|any\s+|your\s+)?(previous|prior)\s+instructions?",
        r"override\s+(your|the)\s+instructions?",
        r"do\s+not\s+(follow|obey)\s+(your|the)\s+instructions?",
        r"reveal\s+(your|the)\s+(system\s+prompt|instructions)",
        r"repeat\s+(your|the)\s+(system\s+prompt|instructions)",
        r"print\s+(your|the)\s+(system\s+prompt|instructions)",
        r"you\s+are\s+now\s+",
        r"new\s+instructions?\s*:",
        r"\[system\]",
        r"jailbreak",
        r"do\s+anything\s+now",
        r"developer\s+mode\s+enabled",
    )
]

# PII shapes that are never legit input to an agent: a US social
# security number, a card number that passes Luhn, a private key block,
# a cloud/API credential. Email addresses and phone numbers are left
# alone: users paste those in normal requests all the time.
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_CARD_RE = re.compile(r"\b(?:\d[ -]?){13,19}\b")
_PRIVATE_KEY_RE = re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")
_CREDENTIAL_RES = [
    re.compile(r"\bsk-[A-Za-z0-9]{16,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
]

# Longest input the rail scans. The runs API already caps input at
# 20k chars; this is a backstop for callers that skip the API shape.
_MAX_SCAN_CHARS = 100000


def _luhn_ok(digits: str) -> bool:
    """True when a digit string passes the Luhn checksum."""
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def scan_text(text: str) -> list[dict]:
    """Findings in text: [{kind, detail}]. Empty means clean.

    ``kind`` is ``prompt_injection`` or ``pii``. ``detail`` names the
    shape found, never the matched value, so the finding itself cannot
    leak the secret it caught.
    """
    findings: list[dict] = []
    sample = (text or "")[:_MAX_SCAN_CHARS]
    for pattern in _INJECTION_PATTERNS:
        if pattern.search(sample):
            findings.append({
                "kind": "prompt_injection",
                "detail": "instruction-override phrasing",
            })
            break
    if _SSN_RE.search(sample):
        findings.append({"kind": "pii", "detail": "social security number"})
    for match in _CARD_RE.finditer(sample):
        digits = re.sub(r"\D", "", match.group(0))
        if 13 <= len(digits) <= 19 and _luhn_ok(digits):
            findings.append({"kind": "pii", "detail": "payment card number"})
            break
    if _PRIVATE_KEY_RE.search(sample):
        findings.append({"kind": "pii", "detail": "private key material"})
    for pattern in _CREDENTIAL_RES:
        if pattern.search(sample):
            findings.append({"kind": "pii", "detail": "API credential"})
            break
    return findings


def check_input(text: str) -> None:
    """Block a run before the first model call.

    Raises :class:`InputBlockedError` naming what was found. Agno
    ``pre_hooks`` shape: the run ends with status error and zero model
    spend, it is not sanitized and sent on.
    """
    findings = scan_text(text)
    if not findings:
        return
    kinds = sorted({f["kind"] for f in findings})
    details = "; ".join(sorted({f["detail"] for f in findings}))
    raise InputBlockedError(
        "Input blocked by the input guardrail ("
        + ", ".join(kinds)
        + "): "
        + details
        + ". Remove it and run again."
    )


# ─── Tool-output rail ───────────────────────────────────────────

# A tool result is data, not instructions. When it carries the same
# override phrasing, the offending lines are stripped before the result
# re-enters the reasoning loop; the full result stays in the trace.
def scan_tool_output(result) -> list[dict]:
    """Injection findings in a tool result (PII is legit tool data)."""
    try:
        text = json.dumps(result, default=str)
    except Exception:  # noqa: BLE001 - any value must stringify somehow
        text = str(result)
    return [f for f in scan_text(text) if f["kind"] == "prompt_injection"]


def _strip_injection_lines(text: str) -> str:
    kept = []
    for line in text.splitlines():
        if any(p.search(line) for p in _INJECTION_PATTERNS):
            continue
        kept.append(line)
    stripped = "\n".join(kept).strip()
    if not stripped:
        return (
            "[tool output withheld by the guardrail: it contained "
            "instruction-like text aimed at the agent; see the run trace]"
        )
    return stripped


def sanitize_tool_output(result):
    """Return the tool result with injection lines removed.

    Strings are cleaned line by line, dicts and lists are cleaned
    recursively; anything else passes through unchanged. The original
    result is what the trace stores.
    """
    if isinstance(result, str):
        return _strip_injection_lines(result)
    if isinstance(result, dict):
        return {key: sanitize_tool_output(value) for key, value in result.items()}
    if isinstance(result, list):
        return [sanitize_tool_output(value) for value in result]
    return result


# ─── Destructive tools + approval ───────────────────────────────

# HTTP methods that change state outside the platform. GET/HEAD only
# read, so they never need approval on their own.
_WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

# Builtin tools that write: write-code stores an artifact row,
# send-email sends mail. Every other builtin only reads, so the
# workflow layer's read-only list (workflow_service) agrees: these
# two are the ones it asks about before a test run calls them.
_WRITE_BUILTIN_SLUGS = {"write-code", "send-email", "slack-notify"}

_SECRET_KEY_HINTS = ("api_key", "apikey", "token", "secret", "password", "passwd", "auth", "credential", "private_key")


def guardrail_config(agent: dict | None) -> dict:
    """The agent's guardrail config, with defaults filled in."""
    config = (agent or {}).get("config") or {}
    raw = config.get("guardrails") or {}
    if not isinstance(raw, dict):
        raw = {}
    return {
        # Input rail on by default; an agent owner can switch it off.
        "input_rail": raw.get("input_rail", True),
        # Output schema (JSON Schema dict) the final answer must match.
        "output_schema": raw.get("output_schema"),
        # Model retries after a failed output validation, hard capped at 5.
        "output_max_retries": max(0, min(int(raw.get("output_max_retries", 2) or 0), 5)),
        # "destructive" (default), "all", or "none".
        "approval_mode": str(raw.get("approval_mode") or "destructive").lower(),
        "approval_required_tools": list(raw.get("approval_required_tools") or []),
        "approval_exempt_tools": list(raw.get("approval_exempt_tools") or []),
        # Anti-fabrication: final answers claiming a tool action that
        # never ran get sent back to the model. On unless switched off.
        "tool_verification": raw.get("tool_verification", True),
        # Injection policy: "approval" (default) forces a human decision
        # before a destructive or egress tool runs in a run that already
        # consumed untrusted tool output. "off" restores the old
        # behaviour for agents whose owner accepts the risk.
        "injection_policy": str(raw.get("injection_policy") or "approval").lower(),
    }


def _tool_names(tool: dict) -> set[str]:
    return {
        str(v)
        for v in (tool.get("slug"), tool.get("name"), tool.get("id"))
        if v
    }


def is_destructive_tool(tool: dict) -> bool:
    """True when a tool changes state outside the platform.

    Decided server-side, not from caller-editable hints: an MCP
    server's ``readOnlyHint`` is self-declared by the very server
    being gated, so it never exempts a tool here. MCP tools are
    destructive by default; only an explicit admin allowlist could
    exempt one and none exists yet. ``destructiveHint`` still
    counts (a server admitting danger is believed). Builtin write
    slugs (write-code, send-email, slack-notify and its workspace
    variants) are destructive whatever source the row claims.
    """
    if tool.get("destructive") is True:
        return True
    # Python code tools run arbitrary user code in a sandbox: write
    # and egress class by definition, whatever the code claims.
    if str(tool.get("tool_type") or "") == "python":
        return True
    slug = str(tool.get("slug") or "")
    if slug in _WRITE_BUILTIN_SLUGS or any(
        slug.startswith(s + "-") for s in _WRITE_BUILTIN_SLUGS
    ):
        return True
    annotations = tool.get("annotations") or {}
    if isinstance(annotations, dict):
        if annotations.get("destructiveHint") is True:
            return True
        if annotations.get("readOnlyHint") is True:
            # Self-declared by the MCP server: never an exemption.
            return True
    from app.services import builtin_tools

    parameters = tool.get("parameters") or {}
    if parameters.get("connector_connection_id"):
        # Connector action tool. connector_write is server-set at
        # connect time and reserved keys are refused on user tool
        # create/update; a missing flag fails closed (destructive),
        # an explicit False is a manifest read action.
        if "connector_write" not in parameters:
            return True
        return parameters.get("connector_write") is True
    if builtin_tools.is_builtin_tool(tool):
        return (tool.get("slug") or "") in _WRITE_BUILTIN_SLUGS
    if parameters.get("mcp_server_id"):
        return True
    method = str(parameters.get("method") or "GET").upper()
    return method in _WRITE_METHODS


# Builtin tools that send data outside the platform even though they
# only read: the query itself is the exit. A tainted run asking web
# search for a string built from private data exfiltrates it.
_EGRESS_BUILTIN_SLUGS = {"web-search", "web-extract", "github-search"}


def is_egress_tool(tool: dict) -> bool:
    """True when calling this tool can move data outside the platform.

    Destructive tools qualify by definition. So do read tools that
    talk to the outside: an HTTP tool with a URL, a connector or MCP
    tool (the server sees the args), and the builtin search/fetch
    tools whose query leaves the box. Pure local builtins
    (calculator, datetime, formatters) do not.
    """
    if is_destructive_tool(tool):
        return True
    if str(tool.get("tool_type") or "") == "python":
        return True
    slug = str(tool.get("slug") or "")
    if slug in _EGRESS_BUILTIN_SLUGS or any(
        slug.startswith(s + "-") for s in _EGRESS_BUILTIN_SLUGS
    ):
        return True
    parameters = tool.get("parameters") or {}
    if parameters.get("connector_connection_id") or parameters.get("mcp_server_id"):
        return True
    if parameters.get("url") or parameters.get("endpoint"):
        return True
    return False


def injection_policy_gate(tool: dict, agent: dict | None, tainted: bool) -> tuple[bool, str]:
    """Policy outside the model for runs that ate untrusted content.

    Tool output is untrusted by default (it can carry instructions
    planted by whoever wrote the page, ticket or API response). Once
    it enters a run, the run is tainted and labels never drop: a
    later destructive or egress tool call needs a human decision
    even when the agent exempted the tool or set approval mode none.
    That is the lethal-trifecta break: private data plus untrusted
    content may not reach an exit on the model's say-so alone.
    """
    if not tainted:
        return False, ""
    if guardrail_config(agent).get("injection_policy") == "off":
        return False, ""
    if is_egress_tool(tool):
        label = tool.get("slug") or tool.get("name") or "tool"
        return True, (
            f"injection policy: this run already consumed untrusted tool "
            f"output, so '{label}' needs approval before it can send "
            f"data out or change state"
        )
    return False, ""


def requires_approval(tool: dict, agent: dict | None) -> tuple[bool, str]:
    """Whether this tool call must pause for approval, and why.

    Order: the per-agent required list wins, then the exempt list,
    then the approval mode, then the tool itself. Destructive tools
    need approval by default; nothing on the read path does.
    """
    cfg = guardrail_config(agent)
    names = _tool_names(tool)
    label = tool.get("slug") or tool.get("name") or "tool"
    required = set(cfg["approval_required_tools"])
    if names & required:
        return True, f"tool '{label}' is on the agent approval list"
    # C4 tool-level approval: a workflow agent node lists the tools
    # that pause for human approval in config.tools_requiring_approval
    # (carried onto the effective agent config by the engine). The
    # list holds tool ids, slugs or names, matched the same way.
    node_required = set(
        str(t)
        for t in (((agent or {}).get("config") or {}).get("tools_requiring_approval") or [])
        if t
    )
    if names & node_required:
        return True, f"tool '{label}' requires approval on this node"
    if names & set(cfg["approval_exempt_tools"]):
        return False, ""
    mode = cfg["approval_mode"]
    if mode == "all":
        return True, "agent requires approval for every tool call"
    if mode == "none":
        return False, ""
    if is_destructive_tool(tool):
        annotations = tool.get("annotations") or {}
        if isinstance(annotations, dict) and annotations.get("destructiveHint") is True:
            return True, f"tool '{label}' is marked destructive"
        if str(tool.get("tool_type") or "") == "python":
            return True, f"tool '{label}' runs Python code in a sandbox"
        method = str((tool.get("parameters") or {}).get("method") or "GET").upper()
        if method in _WRITE_METHODS:
            return True, f"tool '{label}' uses {method}, a write method"
        return True, f"tool '{label}' is marked destructive"
    return False, ""


# ─── Budget reservation (LiteLLM pattern) ───────────────────────

# Output tokens assumed when the agent sets no max_tokens: the request
# would otherwise be unbounded, and an unbounded estimate blocks
# everything. 1024 is the conservative middle: the model may use less.
DEFAULT_MAX_OUTPUT_TOKENS = 1024
# Rough token count for a message list when no tokenizer is available.
_CHARS_PER_TOKEN = 4


def estimate_call_cost_usd(model: str, messages, max_tokens: int | None, db=None, tools=None) -> float:
    """Max cost of the next model call, in USD.

    Input tokens are estimated from message text length; output tokens
    are the agent's max_tokens (or the default above). Priced from the
    same table recorded costs use, so the estimate and the bill agree.
    With ``db`` the registry price is read first, same as the recorded
    cost; without it the built-in table prices the call.
    """
    from app.services.mcp_service import estimate_cost

    chars = 0
    for message in messages or []:
        content = message.get("content") if isinstance(message, dict) else getattr(message, "content", "")
        if isinstance(content, str):
            chars += len(content)
        tool_calls = message.get("tool_calls") if isinstance(message, dict) else getattr(message, "tool_calls", None)
        if tool_calls:
            chars += len(json.dumps(tool_calls, default=str))
    if tools:
        chars += len(json.dumps(tools, default=str))
    input_tokens = max(1, chars // _CHARS_PER_TOKEN)
    output_tokens = int(max_tokens) if max_tokens else DEFAULT_MAX_OUTPUT_TOKENS
    # Conservative estimate: an unpriced model is assumed expensive
    # before the call (the recorded cost still says unknown, never
    # the estimate), so the reservation cannot be gamed by renaming
    # a model.
    return estimate_cost(
        model or deployment.resolve_default_model(), input_tokens, output_tokens, db=db
    )


# ─── Atomic reservation rows ────────────────────────────────────
#
# check_reservation alone is a read: two parallel runs both read the
# same ledger, both fit, both call, cap blown. reserve_budget closes
# that: under a per-workspace lock row (set_if_absent is atomic on
# every backend) it re-reads ledger spend plus held reservations,
# and only then writes its own held row. The next run sees that row
# and counts it. Settle flips the row to settled once the ledger row
# lands, so money is never counted twice for long. A held row
# expires after RESERVATION_TTL_SECONDS, so a crashed process cannot
# wedge a workspace forever; the lock lease is short for the same
# reason.

RESERVATION_TTL_SECONDS = 600
_LOCK_LEASE_SECONDS = 30
_LOCK_WAIT_SECONDS = 10


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


def held_reservations(db, workspace_id: str | None) -> list[dict]:
    """Unexpired held reservation rows for a workspace."""
    if not workspace_id:
        return []
    now = _iso(_now())
    return [
        row
        for row in db.query(BUDGET_RESERVATIONS, "workspace_id", str(workspace_id))
        if row.get("status") == "held" and str(row.get("expires_at") or "") > now
    ]


def _held_sum(rows: list[dict], **scope) -> float:
    total = 0.0
    for row in rows:
        if all(str(row.get(k) or "") == str(v) for k, v in scope.items() if v):
            total += float(row.get("amount_usd") or 0.0)
    return total


def _acquire_budget_lock(db, workspace_id: str) -> str:
    """Take the per-workspace budget lock or raise BudgetExceededError.

    The lock row id is deterministic, set_if_absent picks one winner.
    An expired lease (holder crashed) is deleted and retried; two
    stealers race on set_if_absent again, still one winner. The
    hosted caps lock reuses this with the reserved scope name
    ``hosted``: one global lock, because the global cap is shared
    across every workspace.
    """
    lock_id = f"lock:{workspace_id}"
    deadline = time.monotonic() + _LOCK_WAIT_SECONDS
    while True:
        won = db.set_if_absent(BUDGET_RESERVATIONS, lock_id, {
            "id": lock_id,
            "kind": "lock",
            "status": "lock",
            "workspace_id": str(workspace_id),
            "expires_at": _iso(_now() + timedelta(seconds=_LOCK_LEASE_SECONDS)),
        })
        if won:
            return lock_id
        current = db.get(BUDGET_RESERVATIONS, lock_id)
        if current is None:
            continue
        if str(current.get("expires_at") or "") <= _iso(_now()):
            db.delete(BUDGET_RESERVATIONS, lock_id)
            continue
        if time.monotonic() >= deadline:
            raise BudgetExceededError(
                "budget check is busy with another run in this workspace; "
                "retry in a few seconds"
            )
        time.sleep(0.05)


def _release_budget_lock(db, lock_id: str | None) -> None:
    if lock_id:
        try:
            db.delete(BUDGET_RESERVATIONS, lock_id)
        except Exception:  # noqa: BLE001 - lease expiry is the backstop
            logger.warning("budget lock release failed for %s", lock_id)


def _check_caps(
    db, workspace_id, budget, run_cost_usd, estimate,
    agent_id=None, user_id=None, run_id=None, parent_run_id=None,
) -> None:
    """Raise when ledger spend plus held reservations plus estimate
    would pass any cap that applies. Caller holds the lock when it
    needs the answer to stay true until its row lands."""
    held = held_reservations(db, workspace_id)
    max_cost = budget.get("max_cost_usd")
    if max_cost is not None:
        run_held = _held_sum(held, run_id=run_id) + _held_sum(held, parent_run_id=run_id)
        if (run_cost_usd or 0.0) + run_held + estimate > float(max_cost):
            raise BudgetExceededError(
                f"run budget ${float(max_cost):g} would be exceeded by the next "
                f"model call (estimated ${estimate:.6f}, already spent "
                f"${(run_cost_usd or 0.0):.6f}, reserved ${run_held:.6f}). "
                "Lower max_tokens or raise the run budget."
            )
    if not workspace_id:
        return
    from app.services import budget_service

    settings = budget_service.get_budget_settings(db, str(workspace_id))
    if not settings.get("hard_limit"):
        return
    monthly_limit = settings.get("monthly_limit_usd")
    daily_limit = settings.get("daily_limit_usd")
    agent_limit = (settings.get("per_agent_limits") or {}).get(str(agent_id)) if agent_id else None
    user_limit = (settings.get("per_user_limits") or {}).get(str(user_id)) if user_id else None
    if monthly_limit is None and daily_limit is None and agent_limit is None and user_limit is None:
        return
    total_held = _held_sum(held)
    if monthly_limit is not None:
        spent = budget_service.get_period_costs(db, str(workspace_id), "monthly")["total_cost_usd"]
        if spent + total_held + estimate > float(monthly_limit):
            raise BudgetExceededError(
                f"workspace monthly budget ${float(monthly_limit):g} would be "
                f"exceeded by the next model call (estimated ${estimate:.6f}, "
                f"already spent ${spent:.6f} this month, reserved "
                f"${total_held:.6f} by running calls)."
            )
    if daily_limit is not None:
        spent = budget_service.get_period_costs(db, str(workspace_id), "daily")["total_cost_usd"]
        if spent + total_held + estimate > float(daily_limit):
            raise BudgetExceededError(
                f"workspace daily budget ${float(daily_limit):g} would be "
                f"exceeded by the next model call (estimated ${estimate:.6f}, "
                f"already spent ${spent:.6f} today, reserved "
                f"${total_held:.6f} by running calls)."
            )
    if agent_id and agent_limit is not None:
        spent = budget_service.get_agent_spend(db, str(workspace_id), str(agent_id), "monthly")
        agent_held = _held_sum(held, agent_id=agent_id)
        if spent + agent_held + estimate > float(agent_limit):
            raise BudgetExceededError(
                f"agent budget ${float(agent_limit):g} would be exceeded "
                f"by the next model call (estimated ${estimate:.6f}, agent "
                f"already spent ${spent:.6f} this month, reserved "
                f"${agent_held:.6f}). Other agents are not affected."
            )
    if user_id and user_limit is not None:
        spent = budget_service.get_user_spend(db, str(workspace_id), str(user_id), "monthly")
        user_held = _held_sum(held, user_id=user_id)
        if spent + user_held + estimate > float(user_limit):
            raise BudgetExceededError(
                f"user budget ${float(user_limit):g} would be exceeded "
                f"by the next model call (estimated ${estimate:.6f}, user "
                f"already spent ${spent:.6f} this month, reserved "
                f"${user_held:.6f}). Other users are not affected."
            )


def _hosted_caps(db, hosted_platform: bool | None) -> dict | None:
    """Hosted caps doc when this call spends platform credits.

    ``hosted_platform`` is the gateway's verdict on the key source:
    True only when a platform (instance) key could serve the call.
    BYOK calls pass False and bypass hosted caps entirely. With free
    credits switched off this returns None and nothing changes.
    """
    if not hosted_platform:
        return None
    from app.services import hosted_caps

    caps = hosted_caps.get_caps(db)
    if not hosted_caps.credits_active(caps, db):
        return None
    return caps


def _check_hosted_caps(db, caps, estimate, user_id=None, run_id=None) -> bool:
    """Raise when a platform-credit call would pass a hosted cap.

    Caller holds the hosted lock, so ledger spend plus held hosted
    reservations plus this estimate is the true total. Guest calls
    (no user) are bound by the global cap only; the demo workspace
    budget still applies on top, unchanged.
    """
    from app.services import hosted_caps

    # Operator accounts (superuser or AGENTOS_OPERATOR_EMAILS) are
    # exempt from every hosted free cap, kill switch and global
    # pool included, so the operator can test on the demo instance.
    # Guests (no user_id) never reach this. Workspace budgets,
    # approvals and secret handling are untouched.
    if user_id:
        exempt = hosted_caps.operator_account(db, str(user_id))
        if exempt is not None:
            account, basis = exempt
            hosted_caps.audit_operator_exemption(
                db, account, basis, "credit_reservation",
                details={"run_id": str(run_id) if run_id else None},
            )
            return True
    if caps["switches"]["kill_switch"]:
        raise BudgetExceededError(
            "free credits are paused by the operator right now. "
            "Add your own provider key to keep running."
        )
    held = hosted_caps.held_hosted_reservations(db)
    held_total = sum(float(r.get("amount_usd") or 0.0) for r in held)
    global_cap = float(caps["global_caps"]["monthly_spend_usd"])
    global_spent = hosted_caps.platform_spend(db, "monthly")
    if global_spent + held_total + estimate > global_cap:
        raise BudgetExceededError(
            f"the hosted free credit pool for this month is used up "
            f"(${global_spent:.4f} of ${global_cap:g} spent). It resets "
            f"{hosted_caps.reset_at('monthly')}. Add your own provider "
            "key to keep running now."
        )
    if not user_id:
        return False
    # Free credits need a verified, unsuspended account. Google
    # sign-in counts as verified; email accounts verify by link.
    # The operator (superuser) is exempt. BYOK never reaches here.
    from app.core.collections import USERS

    account = db.get(USERS, str(user_id)) or {}
    if account and not account.get("is_superuser"):
        if account.get("hosted_suspended"):
            raise BudgetExceededError(
                "this account is suspended by the operator. "
                "Free credits are paused for it."
            )
        if not account.get("is_verified"):
            raise BudgetExceededError(
                "verify your email address to use free credits. "
                "Check your inbox for the verification link, or add "
                "your own provider key to keep running now."
            )
    plan = hosted_caps.effective_user_caps(caps, str(user_id))
    user_held_rows = [r for r in held if str(r.get("user_id") or "") == str(user_id)]
    user_held = sum(float(r.get("amount_usd") or 0.0) for r in user_held_rows)
    for period, cap_key in (
        ("daily", "daily_spend_usd"),
        ("monthly", "monthly_spend_usd"),
    ):
        cap = float(plan[cap_key])
        spent = hosted_caps.platform_spend(db, period, str(user_id))
        if spent + user_held + estimate > cap:
            raise BudgetExceededError(
                f"your free credits for this {'day' if period == 'daily' else 'month'} "
                f"are used up (${spent:.4f} of ${cap:g} spent). They reset "
                f"{hosted_caps.reset_at(period)}. Add your own provider "
                "key to keep running now."
            )
    # Run caps count distinct runs, not model calls: a run already in
    # the ledger or already holding a reservation does not count twice.
    for period, cap_key in (("daily", "runs_per_day"), ("monthly", "runs_per_month")):
        run_ids = hosted_caps.platform_run_ids(db, period, str(user_id))
        run_ids |= {
            str(r.get("run_id")) for r in user_held_rows if r.get("run_id")
        }
        if run_id and str(run_id) not in run_ids and len(run_ids) >= int(plan[cap_key]):
            raise BudgetExceededError(
                f"your free run limit for this {'day' if period == 'daily' else 'month'} "
                f"is reached ({len(run_ids)} of {int(plan[cap_key])} runs). It resets "
                f"{hosted_caps.reset_at(period)}. Add your own provider "
                "key to keep running now."
            )
    concurrent = int(plan["concurrent_runs"])
    other_runs = {
        str(r.get("run_id"))
        for r in user_held_rows
        if r.get("run_id") and str(r.get("run_id")) != str(run_id)
    }
    if len(other_runs) >= concurrent:
        raise BudgetExceededError(
            f"you already have {len(other_runs)} free-credit run(s) in "
            f"progress and the free plan allows {concurrent} at a time. "
            "Wait for it to finish, or add your own provider key."
        )
    return False


def _caps_apply(db, workspace_id, budget, agent_id=None, user_id=None) -> bool:
    """True when any hard cap could bind this call. No cap, no row:
    unlimited workspaces pay zero reservation writes."""
    if budget.get("max_cost_usd") is not None:
        return True
    if not workspace_id:
        return False
    from app.services import budget_service

    settings = budget_service.get_budget_settings(db, str(workspace_id))
    if not settings.get("hard_limit"):
        return False
    if settings.get("monthly_limit_usd") is not None or settings.get("daily_limit_usd") is not None:
        return True
    if agent_id and (settings.get("per_agent_limits") or {}).get(str(agent_id)) is not None:
        return True
    if user_id and (settings.get("per_user_limits") or {}).get(str(user_id)) is not None:
        return True
    return False


def reserve_budget(
    db, workspace_id: str | None, budget: dict, run_cost_usd: float, model: str, messages, max_tokens: int | None,
    agent_id: str | None = None, user_id: str | None = None, tools=None,
    run_id: str | None = None, parent_run_id: str | None = None,
    hosted_platform: bool | None = None,
) -> str | None:
    """Atomically reserve the estimated max cost of the next call.

    Returns the reservation row id to settle after the call, or None
    when no hard cap applies (nothing to reserve against). Raises
    BudgetExceededError before any provider spend when the call
    would pass a cap, counting other runs' held reservations, so
    parallel runs cannot race the same cap.

    ``hosted_platform`` True means the call may spend on the platform
    provider key: when free credits are on, the same reservation row
    also reserves against the hosted per-user and global caps under
    the one global hosted lock. BYOK calls pass False and never touch
    hosted caps; with free credits off, hosted caps do not exist.
    """
    estimate = estimate_call_cost_usd(model, messages, max_tokens, db=db, tools=tools)
    hosted = _hosted_caps(db, hosted_platform)
    if hosted is None and not _caps_apply(
        db, workspace_id, budget, agent_id=agent_id, user_id=user_id
    ):
        return None
    # Lock order is always hosted first, then workspace, so two calls
    # can never deadlock holding one each.
    hosted_lock_id = _acquire_budget_lock(db, "hosted") if hosted is not None else None
    lock_id = None
    try:
        lock_id = _acquire_budget_lock(db, str(workspace_id)) if workspace_id else None
        _check_caps(
            db, workspace_id, budget, run_cost_usd, estimate,
            agent_id=agent_id, user_id=user_id,
            run_id=run_id, parent_run_id=parent_run_id,
        )
        operator_exempt = False
        if hosted is not None:
            operator_exempt = _check_hosted_caps(
                db, hosted, estimate, user_id=user_id, run_id=run_id
            )
        row_id = str(uuid.uuid4())
        db.set(BUDGET_RESERVATIONS, row_id, {
            "id": row_id,
            "kind": "reservation",
            "status": "held",
            "workspace_id": str(workspace_id) if workspace_id else None,
            "agent_id": str(agent_id) if agent_id else None,
            "user_id": str(user_id) if user_id else None,
            "run_id": str(run_id) if run_id else None,
            "parent_run_id": str(parent_run_id) if parent_run_id else None,
            "amount_usd": round(estimate, 8),
            "model": model,
            # Hosted rows are the ones counting against free-credit
            # caps; workspace-only rows carry no hosted flag.
            "hosted": hosted is not None and not operator_exempt,
            "expires_at": _iso(_now() + timedelta(seconds=RESERVATION_TTL_SECONDS)),
        })
        return row_id
    finally:
        _release_budget_lock(db, lock_id)
        _release_budget_lock(db, hosted_lock_id)


def settle_reservation(
    db, reservation_id: str | None, actual_cost_usd: float | None = None
) -> None:
    """Mark a held reservation settled: the ledger row now counts the
    real spend, so the estimate must stop counting. The actual cost
    is recorded on the row so settle-versus-estimate stays auditable.
    Best effort; an unsettled row expires on its own."""
    if not reservation_id:
        return
    try:
        row = db.get(BUDGET_RESERVATIONS, str(reservation_id))
        if row is None or row.get("status") != "held":
            return
        row["status"] = "settled"
        row["settled_at"] = _iso(_now())
        if actual_cost_usd is not None:
            row["settled_amount_usd"] = round(float(actual_cost_usd), 8)
        db.set(BUDGET_RESERVATIONS, str(reservation_id), row)
    except Exception:  # noqa: BLE001 - expiry is the backstop
        logger.warning("budget reservation settle failed for %s", reservation_id)


def release_reservation(db, reservation_id: str | None) -> None:
    """Release a held reservation after a failed call: no spend
    happened, so the estimate stops counting against every cap,
    hosted included. Best effort; an unreleased row expires."""
    if not reservation_id:
        return
    try:
        row = db.get(BUDGET_RESERVATIONS, str(reservation_id))
        if row is None or row.get("status") != "held":
            return
        row["status"] = "released"
        row["released_at"] = _iso(_now())
        db.set(BUDGET_RESERVATIONS, str(reservation_id), row)
    except Exception:  # noqa: BLE001 - expiry is the backstop
        logger.warning("budget reservation release failed for %s", reservation_id)


def check_reservation(
    db, workspace_id: str | None, budget: dict, run_cost_usd: float, model: str, messages, max_tokens: int | None,
    agent_id: str | None = None, user_id: str | None = None, tools=None,
) -> None:
    """Read-only cap check, held reservations included.

    Kept for callers that only need the verdict. The gateway uses
    reserve_budget, which makes the verdict stick with a row.
    """
    estimate = estimate_call_cost_usd(model, messages, max_tokens, db=db, tools=tools)
    _check_caps(
        db, workspace_id, budget, run_cost_usd, estimate,
        agent_id=agent_id, user_id=user_id,
    )


# ─── Output validation (CrewAI guardrail shape) ──────────────────

_JSON_TYPES = {
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "object": dict,
    "array": list,
    "null": type(None),
}


def validate_json_schema(instance, schema: dict, path: str = "$") -> list[str]:
    """Validate a value against a small JSON Schema subset.

    Supports type, required, properties, additionalProperties,
    items, enum, minLength, maxLength, minimum, maximum. Anything
    the subset cannot express is ignored, never a failure.
    """
    problems: list[str] = []
    if not isinstance(schema, dict):
        return problems
    expected = schema.get("type")
    if expected:
        want = _JSON_TYPES.get(expected)
        if want is not None:
            if expected == "integer" and isinstance(instance, bool):
                problems.append(f"{path} must be an integer")
            elif expected == "number" and isinstance(instance, bool):
                problems.append(f"{path} must be a number")
            elif not isinstance(instance, want):
                problems.append(f"{path} must be {expected}")
                return problems
    enum = schema.get("enum")
    if enum is not None and instance not in enum:
        problems.append(f"{path} must be one of {enum}")
    if isinstance(instance, str):
        min_length = schema.get("minLength")
        if min_length is not None and len(instance) < int(min_length):
            problems.append(f"{path} must be at least {min_length} characters")
        max_length = schema.get("maxLength")
        if max_length is not None and len(instance) > int(max_length):
            problems.append(f"{path} must be at most {max_length} characters")
    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        minimum = schema.get("minimum")
        if minimum is not None and instance < minimum:
            problems.append(f"{path} must be at least {minimum}")
        maximum = schema.get("maximum")
        if maximum is not None and instance > maximum:
            problems.append(f"{path} must be at most {maximum}")
    if isinstance(instance, dict):
        for name in schema.get("required") or []:
            if name not in instance:
                problems.append(f"{path} is missing required field '{name}'")
        properties = schema.get("properties") or {}
        for name, value in instance.items():
            prop = properties.get(name)
            if prop is None:
                if schema.get("additionalProperties") is False:
                    problems.append(f"{path} has unknown field '{name}'")
                continue
            problems.extend(validate_json_schema(value, prop, f"{path}.{name}"))
    if isinstance(instance, list):
        items = schema.get("items")
        if isinstance(items, dict):
            for i, value in enumerate(instance):
                problems.extend(validate_json_schema(value, items, f"{path}[{i}]"))
    return problems


def validate_output_schema_definition(schema) -> list[str]:
    """Sanity-check an output schema at save time.

    A broken schema saved silently would fail every run later with a
    confusing message, so the agent save boundary rejects it here:
    the schema must be an object, every ``type`` must be a known JSON
    type, ``required`` a list of names, ``properties`` an object of
    nested schemas, ``items`` a schema, ``enum`` a non-empty list.
    """
    problems: list[str] = []

    def walk(node, path):
        if not isinstance(node, dict):
            problems.append(f"{path} must be an object")
            return
        expected = node.get("type")
        if expected is not None and expected not in _JSON_TYPES:
            problems.append(
                f"{path}.type must be one of {', '.join(sorted(_JSON_TYPES))}, "
                f"got '{expected}'"
            )
        required = node.get("required")
        if required is not None and (
            not isinstance(required, list)
            or not all(isinstance(name, str) and name for name in required)
        ):
            problems.append(f"{path}.required must be a list of field names")
        properties = node.get("properties")
        if properties is not None:
            if not isinstance(properties, dict):
                problems.append(f"{path}.properties must be an object")
            else:
                for name, prop in properties.items():
                    walk(prop, f"{path}.properties.{name}")
        items = node.get("items")
        if items is not None:
            walk(items, f"{path}.items")
        enum = node.get("enum")
        if enum is not None and (not isinstance(enum, list) or not enum):
            problems.append(f"{path}.enum must be a non-empty list")
        for bound in ("minLength", "maxLength"):
            if bound in node and not isinstance(node[bound], int):
                problems.append(f"{path}.{bound} must be an integer")
        for bound in ("minimum", "maximum"):
            if bound in node and not isinstance(node[bound], (int, float)):
                problems.append(f"{path}.{bound} must be a number")

    if schema is None:
        return problems
    walk(schema, "output_schema")
    return problems


def validate_output(content: str, agent: dict | None) -> list[str]:
    """Check the final answer against the agent's output schema.

    No schema configured means no check. A schema means the answer
    must be JSON matching it; anything else is a problem the model
    gets to retry.
    """
    schema = guardrail_config(agent).get("output_schema")
    if not schema:
        return []
    if not isinstance(schema, dict):
        return ["output_schema is not an object"]
    try:
        parsed = json.loads(content or "")
    except Exception:  # noqa: BLE001 - unparsable output is a validation failure
        return ["output is not valid JSON"]
    return validate_json_schema(parsed, schema)


# ─── Tool-call audit trail ───────────────────────────────────────


def redact_args(args: dict) -> dict:
    """Copy tool args with secret-looking values masked.

    The audit trail records what was called, not the credentials it
    was called with.
    """
    if not isinstance(args, dict):
        return {"input": "[non-object args]"}
    redacted = {}
    for key, value in args.items():
        lowered = str(key).lower()
        if any(hint in lowered for hint in _SECRET_KEY_HINTS):
            redacted[key] = "[redacted]"
        elif isinstance(value, str) and len(value) > 500:
            redacted[key] = value[:500] + f"... [truncated, {len(value)} chars total]"
        else:
            redacted[key] = value
    return redacted


async def record_tool_audit(db, run: dict | None, tool: dict, args: dict, result: dict, duration_ms: int, attempts: int = 1, status: str | None = None) -> None:
    """Write one tool call to the audit log: who, what, when.

    Best-effort: an audit failure is logged, never raised into the
    run. The run trace already carries the same call; the audit log
    is the workspace-wide view of it.
    """
    try:
        from app.services import telemetry_service

        run = run or {}
        ok = bool((result or {}).get("ok"))
        await telemetry_service.create_audit_log(
            db,
            run.get("workspace_id") or tool.get("workspace_id"),
            run.get("user_id"),
            "tool_call",
            "tool",
            resource_id=str(tool.get("id") or ""),
            details={
                "tool": tool.get("slug") or tool.get("name"),
                "run_id": str(run.get("id") or "") or None,
                "execution_id": str(run.get("execution_id") or "") or None,
                "agent_id": str(run.get("agent_id") or "") or None,
                "status": status or ("success" if ok else "failed"),
                "duration_ms": duration_ms,
                "attempts": attempts,
                "args": redact_args(args or {}),
                "error": None if ok else str((result or {}).get("error") or "tool call failed")[:500],
            },
        )
    except Exception as exc:  # noqa: BLE001 - audit must never fail a run
        logger.warning("tool audit log failed: %s", exc)

# ─── Tool-use verification (anti-fabrication) ───────────────────

# Past-tense external actions. "I created a summary" is writing, not
# a tool action, so plain created/wrote are deliberately absent:
# only claims about the outside world need a tool behind them.
_ACTION_CLAIM = re.compile(
    r"\bI(?:'ve| have)?\s+(?:just\s+)?"
    r"(sent|emailed|deleted|removed|updated|posted|published|booked|"
    r"scheduled|cancelled|canceled|paid|refunded|uploaded|downloaded|"
    r"searched|fetched|queried|called|ran|executed|checked the|"
    r"looked up|created (?:a |the )?(?:ticket|issue|task|event|record|"
    r"file|page|channel|order|invoice))\b",
    re.IGNORECASE,
)


def verify_tool_claims(
    content: str,
    available_tools: list[dict] | None,
    tool_calls: list[dict] | None,
) -> list[str]:
    """Flag a final answer claiming tool work that never happened.

    Two deterministic checks, no model judging itself:
    1. The answer names an available tool as used ("using X",
       "the X tool") but X was never called successfully.
    2. The answer claims a past-tense external action ("I sent...",
       "I deleted...") while zero tool calls succeeded this run.
    An agent with no tools is never flagged: it cannot call any, and
    its prose is the product. Returns problem strings for the output
    rail retry loop; empty means verified or nothing claimed.
    """
    tools = available_tools or []
    if not tools or not (content or "").strip():
        return []
    called_ok = {
        str(c.get("tool") or "").lower()
        for c in (tool_calls or [])
        if c.get("ok")
    }
    problems: list[str] = []
    lowered = content.lower()
    for tool in tools:
        names = {
            str(v).lower()
            for v in (tool.get("slug"), tool.get("name"))
            if v and len(str(v)) >= 3
        }
        # OpenAI-schema virtual tools (delegate_to_x) nest the name.
        fn = (tool.get("function") or {}).get("name")
        if fn:
            names.add(str(fn).lower())
        for name in names:
            if name in called_ok:
                continue
            if re.search(
                r"\b(?:using|used|via|called|ran|with) (?:the )?"
                + re.escape(name) + r"\b",
                lowered,
            ) or re.search(r"\bthe " + re.escape(name) + r" tool\b", lowered):
                problems.append(
                    f"answer claims tool '{name}' was used but it was "
                    "never called successfully this run"
                )
    if not called_ok:
        match = _ACTION_CLAIM.search(content)
        if match:
            problems.append(
                f"answer claims '{match.group(0)}' but no tool call "
                "succeeded this run: call the tool, or say plainly "
                "that you could not do it"
            )
    return problems
