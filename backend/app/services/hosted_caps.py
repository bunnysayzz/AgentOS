"""Hosted free tier caps core (#542, phase 1).

Operator-set caps for a hosted free tier, persisted in the existing
document store (``deployment_settings/hosted_caps``) so the operator
can edit them from the Admin UI with no redeploy. Three layers:

- switches: hosted signup, free credits, kill switch, waitlist. All
  off by default. With free credits off nothing here is enforced and
  the guest demo plus existing workspace budgets behave as before.
- global caps: the whole hosted app (total platform spend per month,
  signups per day).
- plan caps: the free plan default for one user, with a per-user
  override layer the operator can set for a single account.

Enforcement in this phase is the money path: when free credits are on,
a run that would spend on the platform (instance) provider key
reserves against the per-user and global caps inside the existing
budget reservation (see ``guardrails.reserve_budget``), settles on the
actual ledger spend, and releases on failure. A run on the user's own
key (workspace provider override or a session BYOK key) bypasses the
platform caps entirely. The other caps (agents, storage, members and
so on) are persisted and operator-editable here; the creation-path
enforcement for them lands with the signup phase, and no tool is
locked by any of this: only volume is capped.

Platform secrets stay operator-only and user secrets stay write-only:
nothing in this module reads or returns a secret value.
"""

from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone

from app.core.collections import (
    BUDGET_RESERVATIONS,
    DEPLOYMENT_SETTINGS,
    LLM_CALLS,
    USERS,
)
from app.core.config import settings
from app.core.db import normalize_iso

HOSTED_CAPS_DOC_ID = "hosted_caps"

SWITCH_KEYS = (
    "hosted_signup_enabled",
    "free_credits_enabled",
    "kill_switch",
    "waitlist_enabled",
)

# Global caps: the whole hosted app, not one user.
GLOBAL_CAP_DEFAULTS = {
    "monthly_spend_usd": 10.0,
    "signups_per_day": 50,
}

# Free plan caps for one user. Money and run caps are enforced in the
# reservation; the rest are persisted limits for the signup phase.
PLAN_CAP_DEFAULTS = {
    "monthly_spend_usd": 1.0,
    "daily_spend_usd": 0.10,
    "runs_per_day": 30,
    "runs_per_month": 300,
    "concurrent_runs": 1,
    "agents": 10,
    "teams": 3,
    "orchestrators": 3,
    "workflows": 10,
    "prompts": 50,
    "tools": 20,
    "knowledge_collections": 5,
    "knowledge_mb": 50,
    "storage_mb": 100,
    "members": 3,
    "pending_invites": 5,
    "api_keys": 3,
    "mcp_servers": 3,
    "connectors": 5,
    "schedules": 3,
    "schedule_min_interval_hours": 1,
    "retention_days": 30,
    # Per-tool daily volume caps (phase 3). No tool is locked; these
    # only bound how often one hosted user can call each class.
    "web_search_per_day": 20,
    "web_extract_per_day": 20,
    "github_search_per_day": 30,
    "email_sends_per_day": 5,
    "slack_sends_per_day": 20,
    "python_runs_per_day": 50,
    "http_calls_per_day": 100,
    "mcp_calls_per_day": 100,
    "connector_calls_per_day": 100,
    "utility_calls_per_day": 500,
}

_FLOAT_CAPS = {"monthly_spend_usd", "daily_spend_usd"}


def default_caps() -> dict:
    """The full default document: every switch off, plan as above."""
    return {
        "switches": {key: False for key in SWITCH_KEYS},
        "global_caps": dict(GLOBAL_CAP_DEFAULTS),
        "plan_caps": dict(PLAN_CAP_DEFAULTS),
        "user_overrides": {},
    }


def _clean_caps(raw: dict | None, defaults: dict) -> dict:
    """Stored caps over defaults, unknown keys dropped, bad values
    fall back to the default so a corrupt doc can never widen a cap
    by accident or crash the reservation."""
    out = dict(defaults)
    if not isinstance(raw, dict):
        return out
    for key, default in defaults.items():
        value = raw.get(key)
        if value is None:
            continue
        try:
            value = float(value) if key in _FLOAT_CAPS else int(value)
        except (TypeError, ValueError):
            continue
        if value < 0:
            continue
        out[key] = value
    return out


def get_caps(db) -> dict:
    """Effective caps document: stored values over the defaults."""
    caps = default_caps()
    try:
        doc = db.get(DEPLOYMENT_SETTINGS, HOSTED_CAPS_DOC_ID)
    except Exception:
        doc = None
    if not isinstance(doc, dict):
        return caps
    switches = doc.get("switches") or {}
    for key in SWITCH_KEYS:
        if isinstance(switches.get(key), bool):
            caps["switches"][key] = switches[key]
    caps["global_caps"] = _clean_caps(doc.get("global_caps"), GLOBAL_CAP_DEFAULTS)
    caps["plan_caps"] = _clean_caps(doc.get("plan_caps"), PLAN_CAP_DEFAULTS)
    overrides = doc.get("user_overrides") or {}
    if isinstance(overrides, dict):
        for user_id, raw in overrides.items():
            if isinstance(raw, dict) and raw:
                caps["user_overrides"][str(user_id)] = _clean_caps(
                    raw, PLAN_CAP_DEFAULTS
                )
    return caps


def validate_caps_patch(patch: dict) -> dict:
    """Validate an operator patch, returning the cleaned partial doc.

    Raises ValueError naming the bad field. Unknown keys are refused,
    not dropped: a typo in a cap name must not look like a save.
    """
    if not isinstance(patch, dict):
        raise ValueError("caps patch must be an object")
    cleaned: dict = {}
    for section, defaults in (
        ("global_caps", GLOBAL_CAP_DEFAULTS),
        ("plan_caps", PLAN_CAP_DEFAULTS),
    ):
        raw = patch.get(section)
        if raw is None:
            continue
        if not isinstance(raw, dict):
            raise ValueError(f"{section} must be an object")
        section_out = {}
        for key, value in raw.items():
            if key not in defaults:
                raise ValueError(f"unknown cap: {section}.{key}")
            section_out[key] = _validate_cap_value(section, key, value)
        cleaned[section] = section_out
    raw_switches = patch.get("switches")
    if raw_switches is not None:
        if not isinstance(raw_switches, dict):
            raise ValueError("switches must be an object")
        switches_out = {}
        for key, value in raw_switches.items():
            if key not in SWITCH_KEYS:
                raise ValueError(f"unknown switch: {key}")
            if not isinstance(value, bool):
                raise ValueError(f"switch {key} must be true or false")
            switches_out[key] = value
        cleaned["switches"] = switches_out
    raw_overrides = patch.get("user_overrides")
    if raw_overrides is not None:
        if not isinstance(raw_overrides, dict):
            raise ValueError("user_overrides must be an object")
        overrides_out = {}
        for user_id, raw in raw_overrides.items():
            if raw is None:
                # Explicit null clears that user's override.
                overrides_out[str(user_id)] = None
                continue
            if not isinstance(raw, dict):
                raise ValueError(f"user_overrides.{user_id} must be an object or null")
            user_out = {}
            for key, value in raw.items():
                if key not in PLAN_CAP_DEFAULTS:
                    raise ValueError(f"unknown cap: user_overrides.{user_id}.{key}")
                user_out[key] = _validate_cap_value("user_overrides", key, value)
            overrides_out[str(user_id)] = user_out
        cleaned["user_overrides"] = overrides_out
    unknown = set(patch) - {"switches", "global_caps", "plan_caps", "user_overrides"}
    if unknown:
        raise ValueError(f"unknown caps section: {sorted(unknown)[0]}")
    return cleaned


def _validate_cap_value(section: str, key: str, value):
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{section}.{key} must be a number")
    try:
        number = float(value) if key in _FLOAT_CAPS else int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{section}.{key} must be a number") from None
    if key not in _FLOAT_CAPS and float(value) != number:
        raise ValueError(f"{section}.{key} must be a whole number")
    if number < 0:
        raise ValueError(f"{section}.{key} cannot be negative")
    return number


def update_caps(db, patch: dict) -> dict:
    """Apply a validated patch and persist it. Returns the new
    effective document. Raises ValueError on a bad patch."""
    cleaned = validate_caps_patch(patch)
    caps = get_caps(db)
    caps["switches"].update(cleaned.get("switches") or {})
    caps["global_caps"].update(cleaned.get("global_caps") or {})
    caps["plan_caps"].update(cleaned.get("plan_caps") or {})
    for user_id, raw in (cleaned.get("user_overrides") or {}).items():
        if raw is None:
            caps["user_overrides"].pop(user_id, None)
        else:
            merged = dict(caps["user_overrides"].get(user_id) or {})
            merged.update(raw)
            caps["user_overrides"][user_id] = merged
    db.set(DEPLOYMENT_SETTINGS, HOSTED_CAPS_DOC_ID, copy.deepcopy(caps))
    return caps


def effective_user_caps(caps: dict, user_id: str | None) -> dict:
    """Plan caps with this user's override applied on top."""
    plan = dict(caps["plan_caps"])
    if user_id:
        override = (caps.get("user_overrides") or {}).get(str(user_id))
        if override:
            plan.update(override)
    return plan


def credits_active(caps: dict, db=None) -> bool:
    """True when hosted free credits are switched on AND this is the
    demo/hosted deployment. Outside hosted mode credits never
    activate, whatever switch value is stored (personal/self-host
    leak guard). The kill switch is checked separately: it blocks
    platform runs with its own message instead of silently turning
    enforcement off."""
    if db is not None:
        from app.core import deployment

        if not deployment.is_hosted_mode(db):
            return False
    return bool((caps.get("switches") or {}).get("free_credits_enabled"))


def signup_active(caps: dict, db=None) -> bool:
    """Hosted signup switch, gated to demo/hosted mode like credits."""
    if db is not None:
        from app.core import deployment

        if not deployment.is_hosted_mode(db):
            return False
    return bool((caps.get("switches") or {}).get("hosted_signup_enabled"))


def operator_emails() -> set[str]:
    """Operator emails from AGENTOS_OPERATOR_EMAILS, lowercased."""
    raw = settings.AGENTOS_OPERATOR_EMAILS or ""
    return {part.strip().lower() for part in raw.split(",") if part.strip()}


def is_operator_email(email: str | None) -> bool:
    return bool(email) and str(email).strip().lower() in operator_emails()


def operator_basis(account: dict | None) -> str | None:
    """Why this account is cap-exempt, or None when it is not.

    Superuser role or an AGENTOS_OPERATOR_EMAILS match. Guests have
    no account, so guest caps are never exempted here.
    """
    if not account:
        return None
    if account.get("is_superuser"):
        return "superuser"
    if is_operator_email(account.get("email")):
        return "operator_email"
    return None


def is_operator_account(account: dict | None) -> bool:
    return operator_basis(account) is not None


def operator_account(db, user_id: str | None) -> tuple[dict, str] | None:
    """(account, basis) when user_id is an operator, else None."""
    if not user_id:
        return None
    account = db.get(USERS, str(user_id)) or {}
    basis = operator_basis(account)
    if basis is None:
        return None
    return account, basis


def audit_operator_exemption(
    db,
    account: dict,
    basis: str,
    surface: str,
    *,
    workspace_id: str | None = None,
    details: dict | None = None,
) -> None:
    """Audit one cap exemption use. No secret values, ever."""
    from app.services import audit_service

    audit_service.record_security_event(
        db,
        "hosted_operator_cap_exemption",
        user_id=str(account.get("id") or "") or None,
        workspace_id=workspace_id,
        resource_type="hosted_caps",
        details={
            "surface": surface,
            "basis": basis,
            "email": str(account.get("email") or "").strip().lower() or None,
            **(details or {}),
        },
    )


def _operator_user_ids(db) -> set[str]:
    """Ids of every operator account, for global pool accounting."""
    emails = operator_emails()
    ids = set()
    try:
        rows = db.query(USERS)
    except Exception:
        return ids
    for row in rows:
        if row.get("is_superuser") or (
            str(row.get("email") or "").strip().lower() in emails
        ):
            if row.get("id"):
                ids.add(str(row["id"]))
    return ids


def hosted_live(db) -> bool:
    """Hosted tier is live here: hosted mode and signup or credits on.
    Volume caps bind only then, so switches off means zero change."""
    from app.core import deployment

    if not deployment.is_hosted_mode(db):
        return False
    caps = get_caps(db)
    return signup_active(caps, db) or credits_active(caps, db)


# ─── Platform spend from the one ledger ─────────────────────────────
#
# A ledger row is platform spend only when the gateway stamped
# key_source="platform" on it. BYOK rows and rows from before this
# phase (no stamp) never count against hosted caps.


def _period_bounds(period: str, now: datetime | None = None) -> tuple[datetime, datetime]:
    now = now or datetime.now(timezone.utc)
    if period == "daily":
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        return start, start + timedelta(days=1)
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if start.month == 12:
        return start, start.replace(year=start.year + 1, month=1)
    return start, start.replace(month=start.month + 1)


def reset_at(period: str) -> str:
    """ISO time the daily or monthly cap resets (UTC)."""
    _, end = _period_bounds(period)
    return end.isoformat().replace("+00:00", "Z")


def platform_rows(db, period: str, user_id: str | None = None) -> list[dict]:
    """Platform-spend ledger rows in the period, optionally one user."""
    start, _ = _period_bounds(period)
    start_iso = normalize_iso(start.isoformat())
    if user_id:
        rows = db.query_since(LLM_CALLS, "user_id", str(user_id), start_iso)
    else:
        rows = db.query_since(LLM_CALLS, "key_source", "platform", start_iso)
    # Global pool accounting excludes operator spend: the operator
    # is cap-exempt, so their testing must not drain the free pool
    # for everyone else. A per-user query still returns their rows.
    operator_ids = _operator_user_ids(db) if not user_id else set()
    return [
        row
        for row in rows
        if row.get("key_source") == "platform"
        and not row.get("is_error")
        and row.get("created_at")
        and normalize_iso(row.get("created_at")) >= start_iso
        and str(row.get("user_id") or "") not in operator_ids
    ]


def platform_spend(db, period: str, user_id: str | None = None) -> float:
    return round(
        sum(float(row.get("cost_usd") or 0.0) for row in platform_rows(db, period, user_id)),
        8,
    )


def platform_run_ids(db, period: str, user_id: str) -> set[str]:
    """Distinct runs that spent platform credits in the period."""
    return {
        str(row.get("trace_id"))
        for row in platform_rows(db, period, user_id)
        if row.get("trace_id")
    }


def held_hosted_reservations(db) -> list[dict]:
    """Unexpired held hosted reservation rows, every workspace."""
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    operator_ids = _operator_user_ids(db)
    return [
        row
        for row in db.query(BUDGET_RESERVATIONS, "hosted", True)
        if row.get("status") == "held"
        and str(row.get("expires_at") or "") > now
        and str(row.get("user_id") or "") not in operator_ids
    ]


def usage_for_user(db, user_id: str) -> dict:
    """One user's own hosted usage: caps, spend, runs, remaining.

    Only ever computed for the signed-in caller (or by the operator);
    there is no parameter that lets a user read someone else.
    """
    caps = get_caps(db)
    plan = effective_user_caps(caps, user_id)
    held = [
        row for row in held_hosted_reservations(db)
        if str(row.get("user_id") or "") == str(user_id)
    ]
    held_usd = round(sum(float(r.get("amount_usd") or 0.0) for r in held), 8)
    exempt = operator_account(db, user_id)
    out: dict = {
        "free_credits_enabled": credits_active(caps, db),
        "kill_switch": bool(caps["switches"]["kill_switch"]),
        "operator_exempt": exempt is not None,
        "caps": plan,
        "held_reserved_usd": held_usd,
    }
    for period, spend_key, runs_key in (
        ("daily", "daily_spend_usd", "runs_per_day"),
        ("monthly", "monthly_spend_usd", "runs_per_month"),
    ):
        spent = platform_spend(db, period, user_id)
        runs = len(platform_run_ids(db, period, user_id))
        out[period] = {
            "spent_usd": spent,
            "cap_usd": plan[spend_key],
            "remaining_usd": round(max(plan[spend_key] - spent - held_usd, 0.0), 8),
            "runs": runs,
            "runs_cap": plan[runs_key],
            "runs_remaining": max(plan[runs_key] - runs, 0),
            "resets_at": reset_at(period),
        }
    return out
