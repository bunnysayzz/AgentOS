"""Hosted free tier phases 2-4: signup, abuse, metrics, tool caps.

Everything here is gated to the demo/hosted deployment mode
(``deployment.is_hosted_mode``). On personal (shared), local and
server self-host installs these functions are inert: signup follows
the normal registration setting, no caps bind, and the hosted API
answers 404. Even in hosted mode, nothing binds until the operator
turns the signup or credits switch on, and the switches cannot be
turned on until readiness passes (persistent storage, email sender,
Turnstile), so accounts never land on ephemeral disk and credits
never open without verification.

No tool is locked by any of this. Signed-in hosted users get every
tool, connector and MCP server; only daily volume per tool class is
capped, and outside writes keep the existing approval gate.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timedelta, timezone

from app.core.collections import (
    HOSTED_SIGNUPS,
    HOSTED_TOOL_USAGE,
    HOSTED_WAITLIST,
    LLM_CALLS,
    USERS,
    WORKSPACES,
)
from app.core.config import settings
from app.core.db import normalize_iso, now_iso
from app.services import hosted_caps

logger = logging.getLogger(__name__)

# Disposable email domains blocked at hosted signup. Small, obvious
# list; the operator can extend it in code. Blocking is signup-only
# and hosted-only: self-host registration is untouched.
DISPOSABLE_DOMAINS = frozenset(
    {
        "mailinator.com",
        "guerrillamail.com",
        "guerrillamail.net",
        "10minutemail.com",
        "tempmail.com",
        "temp-mail.org",
        "throwawaymail.com",
        "yopmail.com",
        "sharklasers.com",
        "getnada.com",
        "dispostable.com",
        "fakeinbox.com",
        "maildrop.cc",
        "trashmail.com",
        "mintemail.com",
        "mohmal.com",
        "emailondeck.com",
        "burnermail.io",
        "inboxkitten.com",
        "tempinbox.com",
    }
)

# Velocity: one IP may create this many hosted accounts per day.
SIGNUPS_PER_IP_PER_DAY = 3


class HostedError(Exception):
    def __init__(self, message: str, status_code: int = 403):
        self.message = message
        self.status_code = status_code
        super().__init__(message)


def _today_start_iso() -> str:
    now = datetime.now(timezone.utc)
    return normalize_iso(
        now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    )


def _ip_hash(ip: str | None) -> str:
    """Hash the signup IP: velocity checks never store a raw address."""
    return hashlib.sha256((ip or "unknown").encode()).hexdigest()[:32]


def is_disposable_email(email: str) -> bool:
    domain = (email or "").strip().lower().rsplit("@", 1)[-1]
    return domain in DISPOSABLE_DOMAINS


def signups_today(db) -> int:
    start = _today_start_iso()
    return sum(
        1
        for row in db.query(HOSTED_SIGNUPS)
        if row.get("created_at") and normalize_iso(row["created_at"]) >= start
    )


def check_signup_allowed(db, email: str, ip: str | None = None) -> None:
    """Gate a brand-new hosted account. Raises HostedError to refuse.

    Call only in hosted mode for a user who does not exist yet.
    Existing users, the operator admin email and pending invites are
    handled by the caller before this, exactly as registration
    closed works today.
    """
    if hosted_caps.is_operator_email(email):
        hosted_caps.audit_operator_exemption(
            db, {"email": email}, "operator_email", "signup"
        )
        return
    caps = hosted_caps.get_caps(db)
    if not hosted_caps.signup_active(caps, db):
        if caps["switches"].get("waitlist_enabled"):
            raise HostedError(
                "Signup is not open yet. Join the waitlist and we will "
                "email you when a spot opens.",
                status_code=403,
            )
        raise HostedError(
            "Registration is closed on this deployment. "
            "Ask the operator for an invite.",
            status_code=403,
        )
    if is_disposable_email(email):
        raise HostedError(
            "Disposable email addresses cannot sign up for the free "
            "tier. Use an address you keep.",
            status_code=403,
        )
    daily_cap = int(caps["global_caps"]["signups_per_day"])
    if signups_today(db) >= daily_cap:
        if caps["switches"].get("waitlist_enabled"):
            raise HostedError(
                "Today's signup spots are full. Join the waitlist and "
                "we will email you when a spot opens.",
                status_code=429,
            )
        raise HostedError(
            "Today's signup limit is reached. Try again tomorrow.",
            status_code=429,
        )
    start = _today_start_iso()
    ip_hash = _ip_hash(ip)
    same_ip = sum(
        1
        for row in db.query(HOSTED_SIGNUPS, "ip_hash", ip_hash)
        if row.get("created_at") and normalize_iso(row["created_at"]) >= start
    )
    if same_ip >= SIGNUPS_PER_IP_PER_DAY:
        raise HostedError(
            "Too many accounts were created from this network today. "
            "Try again tomorrow.",
            status_code=429,
        )


def record_signup(db, user: dict, ip: str | None = None, method: str = "") -> None:
    """Ledger row for the daily cap and velocity checks."""
    db.add(
        HOSTED_SIGNUPS,
        {
            "user_id": str(user.get("id") or ""),
            "email_domain": (user.get("email") or "").rsplit("@", 1)[-1],
            "ip_hash": _ip_hash(ip),
            "method": method,
            "created_at": now_iso(),
        },
    )


# ─── Turnstile ──────────────────────────────────────────────────────


def turnstile_configured() -> bool:
    return bool(
        (settings.AGENTOS_TURNSTILE_SITE_KEY or "").strip()
        and (settings.AGENTOS_TURNSTILE_SECRET_KEY or "").strip()
    )


async def verify_turnstile(token: str | None, ip: str | None = None) -> None:
    """Verify a Turnstile token when configured. Raises HostedError.

    Unconfigured means no captcha check (readiness blocks turning
    credits on in that state, and signup readiness warns). Google
    sign-in is exempt at the caller: a verified Google account is
    the stronger proof.
    """
    if not turnstile_configured():
        return
    if not (token or "").strip():
        raise HostedError(
            "Complete the captcha check, then sign up again.",
            status_code=400,
        )
    import httpx

    try:
        async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
            resp = await client.post(
                "https://challenges.cloudflare.com/turnstile/v0/siteverify",
                data={
                    "secret": settings.AGENTOS_TURNSTILE_SECRET_KEY,
                    "response": token,
                    **({"remoteip": ip} if ip else {}),
                },
            )
        data = resp.json()
    except Exception:
        raise HostedError(
            "The captcha check could not be verified. Try again.",
            status_code=503,
        ) from None
    if not data.get("success"):
        raise HostedError(
            "The captcha check failed. Complete it again, then sign up.",
            status_code=400,
        )


# ─── Readiness: switches stay off until the base is real ───────────


def readiness(db) -> dict:
    """What must be true before signup or credits may turn on.

    Persistent storage: a non-SQLite backend, or the operator
    attesting the SQLite file is on a durable volume. Email sender
    for verification mail. Turnstile for captcha. Google sign-in
    configured (Firebase or SSO) is reported, not required: email
    signup works without it.
    """
    from app.core import deployment
    from app.services import email_service

    backend = settings.effective_storage_backend
    persistent = backend != "sqlite" or bool(
        settings.AGENTOS_HOSTED_PERSISTENT_STORAGE
    )
    google = bool(settings.firebase_configured)
    if not google:
        try:
            from app.services import sso as sso_service

            google = bool(sso_service.get_sso_config(db)["configured"])
        except Exception:
            google = False
    return {
        "hosted_mode": deployment.is_hosted_mode(db),
        "persistent_storage": persistent,
        "storage_backend": backend,
        "email_sender": bool(email_service.email_enabled(db)),
        "turnstile": turnstile_configured(),
        "google_signin": google,
        "signup_ready": bool(
            deployment.is_hosted_mode(db) and persistent
        ),
        "credits_ready": bool(
            deployment.is_hosted_mode(db)
            and persistent
            and email_service.email_enabled(db)
            and turnstile_configured()
        ),
    }


def check_switches_may_turn_on(db, patch: dict) -> None:
    """Refuse turning signup or credits on before readiness passes.

    Turning switches off is always allowed. This is the guard that
    keeps the demo switches off until persistent Postgres, the email
    sender and Turnstile exist, even if the operator clicks early.
    """
    switches = (patch or {}).get("switches") or {}
    state = readiness(db)
    if switches.get("hosted_signup_enabled") and not state["signup_ready"]:
        raise HostedError(
            "Hosted signup needs persistent storage first (Postgres "
            "or another non-ephemeral backend). Accounts must not "
            "land on a disk that resets. Provision storage, then "
            "turn signup on.",
            status_code=409,
        )
    if switches.get("free_credits_enabled") and not state["credits_ready"]:
        missing = []
        if not state["persistent_storage"]:
            missing.append("persistent storage")
        if not state["email_sender"]:
            missing.append("an email sender for verification mail")
        if not state["turnstile"]:
            missing.append("Turnstile captcha keys")
        raise HostedError(
            "Free credits need " + ", ".join(missing) + " first. "
            "Set those up, then turn credits on.",
            status_code=409,
        )


# ─── Waitlist ───────────────────────────────────────────────────────


def join_waitlist(db, email: str, ip: str | None = None) -> dict:
    email = (email or "").strip().lower()
    if "@" not in email or "." not in email.rsplit("@", 1)[-1]:
        raise HostedError("Enter a valid email address.", status_code=400)
    if is_disposable_email(email):
        raise HostedError(
            "Disposable email addresses cannot join the waitlist.",
            status_code=400,
        )
    existing = [
        r for r in db.query(HOSTED_WAITLIST, "email", email) if not r.get("deleted_at")
    ]
    if existing:
        return {"joined": True, "already": True, "position": _waitlist_position(db, email)}
    db.add(
        HOSTED_WAITLIST,
        {"email": email, "ip_hash": _ip_hash(ip), "created_at": now_iso()},
    )
    return {"joined": True, "already": False, "position": _waitlist_position(db, email)}


def _waitlist_position(db, email: str) -> int:
    rows = sorted(
        (r for r in db.query(HOSTED_WAITLIST) if not r.get("deleted_at")),
        key=lambda r: str(r.get("created_at") or ""),
    )
    for index, row in enumerate(rows, start=1):
        if row.get("email") == email:
            return index
    return len(rows)


def list_waitlist(db) -> list[dict]:
    rows = sorted(
        (r for r in db.query(HOSTED_WAITLIST) if not r.get("deleted_at")),
        key=lambda r: str(r.get("created_at") or ""),
    )
    return [
        {"email": r.get("email"), "created_at": r.get("created_at")}
        for r in rows
    ]


# ─── Suspend ────────────────────────────────────────────────────────


def set_suspended(db, user_id: str, suspended: bool, reason: str = "") -> dict:
    user = db.get(USERS, str(user_id))
    if not user:
        raise HostedError("User not found.", status_code=404)
    if hosted_caps.is_operator_account(user):
        raise HostedError("The operator account cannot be suspended.", status_code=400)
    user["hosted_suspended"] = bool(suspended)
    user["hosted_suspend_reason"] = (reason or "")[:300] if suspended else ""
    user["is_active"] = not suspended
    user["updated_at"] = now_iso()
    db.set(USERS, str(user_id), user)
    return {
        "user_id": str(user_id),
        "email": user.get("email"),
        "suspended": bool(suspended),
    }


# ─── Per-tool volume caps ───────────────────────────────────────────

_TOOL_CLASS_BY_SLUG = {
    "web-search": "web_search_per_day",
    "web-extract": "web_extract_per_day",
    "github-search": "github_search_per_day",
    "send-email": "email_sends_per_day",
    "slack-notify": "slack_sends_per_day",
    "calculator": "utility_calls_per_day",
    "current-datetime": "utility_calls_per_day",
    "uuid-generator": "utility_calls_per_day",
    "json-formatter": "utility_calls_per_day",
    "word-counter": "utility_calls_per_day",
    "write-code": "utility_calls_per_day",
    "search-knowledge-base": "utility_calls_per_day",
    "get-order-status": "utility_calls_per_day",
}


def tool_cap_key(tool: dict) -> str:
    slug = str(tool.get("slug") or "")
    for base, key in _TOOL_CLASS_BY_SLUG.items():
        if slug == base or slug.startswith(base + "-"):
            return key
    tool_type = str(tool.get("tool_type") or "")
    if tool_type == "python":
        return "python_runs_per_day"
    if tool_type in ("mcp", "custom_mcp") or slug.startswith("mcp:"):
        return "mcp_calls_per_day"
    if tool_type == "connector" or (tool.get("parameters") or {}).get(
        "connector_connection_id"
    ):
        return "connector_calls_per_day"
    if tool_type in ("http", "webhook"):
        return "http_calls_per_day"
    return "utility_calls_per_day"


def tool_usage_today(db, user_id: str) -> dict[str, int]:
    start = _today_start_iso()
    counts: dict[str, int] = {}
    for row in db.query(HOSTED_TOOL_USAGE, "user_id", str(user_id)):
        if row.get("created_at") and normalize_iso(row["created_at"]) >= start:
            key = str(row.get("cap_key") or "")
            counts[key] = counts.get(key, 0) + 1
    return counts


def check_and_record_tool_call(db, tool: dict, user_id: str | None) -> dict | None:
    """Bound one tool call for a hosted user. None means allowed.

    Returns an error result dict when today's cap for this tool
    class is used up. Inert outside hosted mode, while switches are
    off, for guests (existing guest caps apply) and for the
    operator. The call is recorded before execution so a failing
    call still counts against volume, like a search quota.
    """
    if not user_id or not hosted_caps.hosted_live(db):
        return None
    account = db.get(USERS, str(user_id)) or {}
    basis = hosted_caps.operator_basis(account)
    if basis is not None:
        hosted_caps.audit_operator_exemption(
            db, account, basis, "tool_volume",
            details={"tool_slug": str(tool.get("slug") or "")[:120]},
        )
        return None
    if account.get("hosted_suspended"):
        return {
            "ok": False,
            "error": "This account is suspended by the operator.",
        }
    caps = hosted_caps.get_caps(db)
    plan = hosted_caps.effective_user_caps(caps, str(user_id))
    key = tool_cap_key(tool)
    cap = int(plan.get(key) or 0)
    used = tool_usage_today(db, str(user_id)).get(key, 0)
    if used >= cap:
        return {
            "ok": False,
            "error": (
                f"Daily limit reached for this tool ({used} of {cap} "
                "calls today). It resets at midnight UTC. Other tools "
                "still work."
            ),
        }
    db.add(
        HOSTED_TOOL_USAGE,
        {
            "user_id": str(user_id),
            "cap_key": key,
            "tool_slug": str(tool.get("slug") or "")[:120],
            "created_at": now_iso(),
        },
    )
    return None


def email_send_allowed(db, user_id: str | None, to: str) -> dict | None:
    """Verified-own-email-first rule for the send-email tool.

    Inert outside the live hosted tier. Inside it: the account must
    be verified, and the first successful send must go to the
    account's own address. After that, any address is allowed under
    the daily cap and the existing approval gate. Returns an error
    result dict to refuse, None to allow.
    """
    if not user_id or not hosted_caps.hosted_live(db):
        return None
    account = db.get(USERS, str(user_id)) or {}
    basis = hosted_caps.operator_basis(account)
    if basis is not None:
        # Cap and verified-own-first exempt only. The approval gate
        # for outside writes still applies in the execution engine.
        hosted_caps.audit_operator_exemption(
            db, account, basis, "email_send"
        )
        return None
    if not account.get("is_verified"):
        return {
            "ok": False,
            "error": (
                "Verify your email address before sending email. "
                "Check your inbox for the verification link."
            ),
        }
    own = str(account.get("email") or "").strip().lower()
    if (to or "").strip().lower() == own:
        return None
    sent_own = any(
        row.get("cap_key") == "email_sends_per_day"
        and row.get("sent_to_own")
        for row in db.query(HOSTED_TOOL_USAGE, "user_id", str(user_id))
    )
    if not sent_own:
        return {
            "ok": False,
            "error": (
                "Send your first email to your own verified address "
                f"({own}) to prove the sender works. After that you "
                "can send to other addresses under the daily cap."
            ),
        }
    return None


def mark_email_sent_to_own(db, user_id: str | None, to: str) -> None:
    """Stamp today's email usage row when a send to self succeeds."""
    if not user_id:
        return
    account = db.get(USERS, str(user_id)) or {}
    if (to or "").strip().lower() != str(account.get("email") or "").lower():
        return
    rows = [
        r
        for r in db.query(HOSTED_TOOL_USAGE, "user_id", str(user_id))
        if r.get("cap_key") == "email_sends_per_day" and not r.get("sent_to_own")
    ]
    if rows:
        row = sorted(rows, key=lambda r: str(r.get("created_at") or ""))[-1]
        row["sent_to_own"] = True
        db.set(HOSTED_TOOL_USAGE, str(row["id"]), row)


# ─── Creation caps ──────────────────────────────────────────────────

_CREATION_COLLECTIONS = {}


def check_creation_cap(db, workspace_id: str, kind: str) -> None:
    """Bound how many of one kind a hosted workspace holds.

    Kind is a plan cap key (agents, workflows, prompts, tools,
    teams, orchestrators). Counts live rows in the workspace.
    Inert outside the live hosted tier and for the operator's own
    workspaces. Raises HostedError with a plain message.
    """
    if not workspace_id or not hosted_caps.hosted_live(db):
        return
    workspace = db.get(WORKSPACES, str(workspace_id)) or {}
    if workspace.get("is_demo"):
        return
    owner_id = str(workspace.get("owner_id") or "")
    owner = db.get(USERS, owner_id) or {} if owner_id else {}
    basis = hosted_caps.operator_basis(owner)
    if basis is not None:
        hosted_caps.audit_operator_exemption(
            db, owner, basis, "creation_cap",
            workspace_id=str(workspace_id),
            details={"kind": kind},
        )
        return
    from app.core import collections as coll

    collection = {
        "agents": coll.AGENTS,
        "workflows": coll.WORKFLOWS,
        "prompts": coll.PROMPTS,
        "tools": coll.TOOLS,
        "teams": coll.AGENT_TEAMS,
        "orchestrators": coll.ORCHESTRATORS,
    }.get(kind)
    if not collection:
        return
    caps = hosted_caps.get_caps(db)
    plan = hosted_caps.effective_user_caps(caps, owner_id or None)
    cap = int(plan.get(kind) or 0)
    count = sum(
        1
        for row in db.query(collection, "workspace_id", str(workspace_id))
        if not row.get("deleted_at")
    )
    if count >= cap:
        raise HostedError(
            f"Free plan limit reached: {count} of {cap} {kind} in this "
            "workspace. Delete one to create another, or self-host "
            "for no caps.",
            status_code=403,
        )


# ─── Metrics ────────────────────────────────────────────────────────


def metrics(db) -> dict:
    """Operator numbers: signups, waitlist, credits, tool volume."""
    caps = hosted_caps.get_caps(db)
    week_ago = normalize_iso(
        (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    )
    signups = list(db.query(HOSTED_SIGNUPS))
    users = [u for u in db.query(USERS) if not u.get("deleted_at")]
    platform_month = hosted_caps.platform_spend(db, "monthly")
    tool_rows = list(db.query(HOSTED_TOOL_USAGE))
    by_class: dict[str, int] = {}
    for row in tool_rows:
        if row.get("created_at") and normalize_iso(row["created_at"]) >= week_ago:
            key = str(row.get("cap_key") or "")
            by_class[key] = by_class.get(key, 0) + 1
    first_run_users = {
        str(r.get("user_id"))
        for r in db.query(LLM_CALLS, "key_source", "platform")
        if r.get("user_id")
    }
    return {
        "signups_total": len(signups),
        "signups_today": signups_today(db),
        "signups_per_day_cap": int(caps["global_caps"]["signups_per_day"]),
        "waitlist": len(list_waitlist(db)),
        "users_total": len(users),
        "users_verified": sum(1 for u in users if u.get("is_verified")),
        "users_suspended": sum(1 for u in users if u.get("hosted_suspended")),
        "users_ran_on_credits": len(first_run_users),
        "platform_spend_month_usd": platform_month,
        "platform_cap_month_usd": caps["global_caps"]["monthly_spend_usd"],
        "tool_calls_last_7d": by_class,
        "switches": caps["switches"],
        "readiness": readiness(db),
    }


# ─── Personal workspace seeding (phase 2) ───────────────────────────


async def seed_hosted_personal(db, user: dict) -> dict | None:
    """Seed a new hosted user's Personal workspace, full starter.

    Idempotent by the hosted_seeded marker. Inert outside hosted
    mode. The user lands on editable copies: 4 active agents, teams,
    orchestrators, 6 workflows with sample inputs, prompts,
    knowledge, memory, eval and A/B, every public builtin including
    send-email, workspace knowledge/order/Slack-preview tools, the
    starter pack (weather, currency, QR, Python) and an HTTP example
    tool. Nothing is feature-locked; caps bound volume only.
    """
    from app.core import deployment

    if not deployment.is_hosted_mode(db):
        return None
    from app.services import demo_service, starter_pack_service, workspace_service

    workspace = await workspace_service.ensure_personal_workspace(db, user)
    if workspace.get("hosted_seeded"):
        return workspace
    workspace = await demo_service.seed_demo_workspace(
        db, user, target_workspace=workspace
    )
    await starter_pack_service.install_starter_pack(
        db, workspace, user_id=str(user.get("id") or "")
    )
    await _seed_extra_tools(db, workspace)
    fresh = db.get(WORKSPACES, str(workspace["id"])) or workspace
    fresh["hosted_seeded"] = True
    db.set(WORKSPACES, str(fresh["id"]), dict(fresh))
    return fresh


async def _seed_extra_tools(db, workspace: dict) -> None:
    """Send-email and HTTP example tools in the user's workspace."""
    from app.core.collections import TOOLS
    from app.schemas.tool import ToolCreate
    from app.services import tool_service

    ws_id = str(workspace["id"])
    suffix = ws_id[:8]
    existing = {
        str(r.get("slug"))
        for r in db.query(TOOLS, "workspace_id", ws_id)
        if not r.get("deleted_at")
    }
    extras = [
        ToolCreate(
            name="Send Email",
            slug=f"send-email-{suffix}",
            description=(
                "Send one plain text email. Approval first. Your first "
                "send goes to your own verified address, then any "
                "address under the daily cap."
            ),
            tool_type="builtin",
            source="builtin",
            schema_definition={
                "type": "object",
                "properties": {
                    "to": {"type": "string", "description": "Recipient email"},
                    "subject": {"type": "string", "description": "Subject line"},
                    "message": {"type": "string", "description": "Plain text body"},
                },
                "required": ["to", "message"],
            },
            parameters={"sample_input": {"to": "your own verified email", "subject": "Hello from AgentOS", "message": "First send test."}},
            auth_type="none",
            is_public=False,
            tags=["email", "notify", "hosted-starter"],
        ),
        ToolCreate(
            name="HTTP Example (GitHub Zen)",
            slug=f"http-example-{suffix}",
            description=(
                "A real HTTP GET tool with no key. Edit the source URL "
                "to call your own API; secrets go in workspace Secrets, "
                "never in the URL you share."
            ),
            tool_type="http",
            source="https://api.github.com/zen",
            schema_definition={"type": "object", "properties": {}},
            parameters={"method": "GET", "sample_input": {}},
            auth_type="none",
            is_public=False,
            tags=["http", "example", "hosted-starter"],
        ),
    ]
    for tool_in in extras:
        if tool_in.slug not in existing:
            await tool_service.create_tool(
                db, tool_in, workspace_id=ws_id, server_managed=True
            )
