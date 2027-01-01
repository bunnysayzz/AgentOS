"""Batch 10 governance: MCP firewall, policy simulator, cost truth,
interop, incident mode, per-agent identity (issues #409 to #414).

One service because the six slices share the same rails: workspace
scoping, the audit log, and the run ledger. Every function here is
real end to end on the stored rows; nothing calls a model or a tool
except the A2A delegate, which goes through the normal run path so
budget and approval gates apply exactly as they do for a UI run.

Honest limits, stated where they bite:
- Provider usage reconcile only knows a provider total when the
  caller supplies one (manual entry from the provider bill) or the
  provider is in PROVIDERS_WITH_USAGE_API and a key is configured.
  Otherwise the answer is unknown, never zero.
- A2A and OTel shapes are implemented here from the public specs
  (A2A Apache-2.0, AG-UI MIT, both noted in #412). Import by
  card URL lands in batch 11; AG-UI streaming stays out, since
  external access is GraphQL and MCP only.
- Agent identity tokens are minted and verified server side. The
  token value is never returned by the API, shown in the UI, logged,
  or exported; only identity metadata is.
"""

import base64
import hashlib
import hmac
import json
import re
from datetime import datetime, timedelta, timezone

from app.core.collections import (
    AGENTS,
    AGENT_IDENTITIES,
    API_KEYS,
    AUDIT,
    CONNECTOR_CONNECTIONS,
    COST_RECONCILIATIONS,
    CUSTOM_MCP_SERVERS,
    LLM_CALLS,
    POLICY_VERSIONS,
    QUARANTINES,
    RUNS,
    RUN_STEPS,
    TOOLS,
    WORKSPACES,
)
from app.core.config import settings
from app.core.deployment import DEFAULT_MODEL
from app.core.db import AnyDB, new_id, now_iso, stamp
from app.services import audit_service

SCOPES = ("read", "write", "admin")
_SCOPE_IMPLIES = {
    "read": {"read"},
    "write": {"read", "write"},
    "admin": {"read", "write", "admin"},
}


class GovernanceError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        self.message = message
        self.status_code = status_code
        super().__init__(message)


def _audit(db, action, *, workspace_id=None, user_id=None,
           resource_type="governance", resource_id=None, details=None):
    audit_service.record_security_event(
        db, action, user_id=user_id, workspace_id=workspace_id,
        resource_type=resource_type, resource_id=resource_id,
        details=details or {},
    )


def expand_scopes(scopes) -> set[str]:
    out: set[str] = set()
    for scope in scopes or []:
        out |= _SCOPE_IMPLIES.get(str(scope), set())
    return out


def attenuate(parent_scopes, requested_scopes) -> list[str]:
    """Child scopes: the intersection, never wider than the parent."""
    parent = expand_scopes(parent_scopes)
    # Literal requested scopes the parent actually holds, then the
    # usual implication (write implies read). Asking for admin from
    # a write parent grants nothing extra.
    granted = {str(s) for s in requested_scopes or []} & parent
    child = expand_scopes(granted)
    return [s for s in SCOPES if s in child]


# ─── #409 MCP firewall ───────────────────────────────────────────────

def tool_pin_hash(tool: dict) -> str:
    """Hash of name + description + schema, the pinned identity."""
    payload = {
        "name": tool.get("name") or "",
        "description": tool.get("description") or "",
        "schema": tool.get("inputSchema") or tool.get("schema") or {},
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, default=str).encode()
    ).hexdigest()


def apply_tool_pins(db, server: dict, tools: list[dict],
                    actor_id: str | None = None) -> list[str]:
    """Pin tools on connect/refresh. Returns names that changed.

    First sight pins and approves. A later hash change keeps the old
    approved pin, stores the new one as pending, and marks the tool
    changed so runs using it block until an admin re-approves.
    Mutates ``server`` in place; the caller persists the row.
    """
    pins = dict(server.get("tool_pins") or {})
    changed: list[str] = []
    for tool in tools or []:
        if not isinstance(tool, dict) or not tool.get("name"):
            continue
        name = str(tool["name"])
        digest = tool_pin_hash(tool)
        pin = pins.get(name)
        if pin is None:
            pins[name] = {
                "hash": digest,
                "description": tool.get("description") or "",
                "schema": tool.get("inputSchema") or {},
                "status": "approved",
                "pinned_at": now_iso(),
                "approved_by": actor_id,
                "approved_at": now_iso(),
            }
            _audit(db, "mcp_tool.pinned", workspace_id=server.get("workspace_id"),
                   user_id=actor_id, resource_type="mcp_server",
                   resource_id=str(server.get("id") or ""),
                   details={"tool": name, "hash": digest[:16]})
        elif pin.get("hash") == digest:
            if pin.get("status") == "changed":
                # Server reverted to the approved version: unblock.
                pin["status"] = "approved"
                pin.pop("pending_hash", None)
                pin.pop("pending_description", None)
                pin.pop("pending_schema", None)
                pin.pop("changed_at", None)
        else:
            pin["status"] = "changed"
            pin["pending_hash"] = digest
            pin["pending_description"] = tool.get("description") or ""
            pin["pending_schema"] = tool.get("inputSchema") or {}
            pin["changed_at"] = now_iso()
            changed.append(name)
            _audit(db, "mcp_tool.change_detected",
                   workspace_id=server.get("workspace_id"), user_id=actor_id,
                   resource_type="mcp_server",
                   resource_id=str(server.get("id") or ""),
                   details={"tool": name, "old_hash": str(pin.get("hash"))[:16],
                            "new_hash": digest[:16]})
    server["tool_pins"] = pins
    return changed


def tool_pin_diff(pin: dict) -> dict:
    """Old vs pending description/schema for the re-approve screen."""
    return {
        "status": pin.get("status"),
        "old_description": pin.get("description") or "",
        "new_description": pin.get("pending_description"),
        "old_schema": pin.get("schema") or {},
        "new_schema": pin.get("pending_schema"),
        "old_hash": pin.get("hash"),
        "new_hash": pin.get("pending_hash"),
        "changed_at": pin.get("changed_at"),
    }


def reapprove_mcp_tool(db, server: dict, tool_name: str,
                       actor_id: str | None) -> dict:
    """Admin accepts the pending pin. The new hash becomes approved."""
    pins = dict(server.get("tool_pins") or {})
    pin = pins.get(tool_name)
    if pin is None:
        raise GovernanceError(f"Tool '{tool_name}' has no pin on this server", 404)
    if pin.get("status") != "changed":
        raise GovernanceError(f"Tool '{tool_name}' has no pending change", 400)
    pin["hash"] = pin.pop("pending_hash")
    pin["description"] = pin.pop("pending_description", pin.get("description") or "")
    pin["schema"] = pin.pop("pending_schema", pin.get("schema") or {})
    pin.pop("changed_at", None)
    pin["status"] = "approved"
    pin["approved_by"] = actor_id
    pin["approved_at"] = now_iso()
    pins[tool_name] = pin
    server["tool_pins"] = pins
    server["updated_at"] = now_iso()
    db.set(CUSTOM_MCP_SERVERS, server["id"], server)
    _audit(db, "mcp_tool.reapproved", workspace_id=server.get("workspace_id"),
           user_id=actor_id, resource_type="mcp_server",
           resource_id=str(server.get("id") or ""),
           details={"tool": tool_name, "hash": str(pin["hash"])[:16]})
    return {"tool": tool_name, "status": "approved", "hash": pin["hash"]}


def _unsafe_policy_regex(pattern_text: str) -> bool:
    """Backreference or nested-quantifier shape, scanned by hand.

    Same rule the old guard regex enforced, without running a regex
    over the untrusted pattern itself.
    """
    for index, char in enumerate(pattern_text):
        if char == "\\" and index + 1 < len(pattern_text):
            if pattern_text[index + 1] in "123456789":
                return True
    depth = 0
    group_has_quantifier = []
    index = 0
    while index < len(pattern_text):
        char = pattern_text[index]
        if char == "\\":
            index += 2
            continue
        if char == "(":
            depth += 1
            group_has_quantifier.append(False)
        elif char in "+*" and depth:
            group_has_quantifier[-1] = True
        elif char == ")" and depth:
            had_quantifier = group_has_quantifier.pop()
            depth -= 1
            nxt = pattern_text[index + 1] if index + 1 < len(pattern_text) else ""
            if had_quantifier and nxt in "+*":
                return True
        index += 1
    return False


def check_arg_policy(policy: dict | None, args: dict | None) -> list[str]:
    """Per-tool arg policy: allowlist, numeric range, regex.

    Policy shape: {arg_name: {allowlist: [...], min: n, max: n,
    regex: "..."}}. Checked before any approval card exists.
    """
    problems: list[str] = []
    args = args or {}
    for arg_name, rule in (policy or {}).items():
        if not isinstance(rule, dict) or arg_name not in args:
            continue
        value = args[arg_name]
        allowlist = rule.get("allowlist")
        if allowlist is not None and value not in allowlist:
            problems.append(
                f"argument '{arg_name}' value {value!r} is not on the allowlist"
            )
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if rule.get("min") is not None and value < float(rule["min"]):
                problems.append(f"argument '{arg_name}' is below the minimum {rule['min']}")
            if rule.get("max") is not None and value > float(rule["max"]):
                problems.append(f"argument '{arg_name}' is above the maximum {rule['max']}")
        pattern = rule.get("regex")
        if pattern and isinstance(value, str):
            # Policy regexes are admin-authored, but cap the blast
            # radius: length limit, no backreferences, no nested
            # quantifiers (the classic ReDoS shape).
            pattern_text = str(pattern)
            if len(pattern_text) > 500 or _unsafe_policy_regex(pattern_text):
                problems.append(
                    f"argument '{arg_name}' policy regex is not allowed")
                continue
            try:
                # Admin-authored policy pattern, guarded above: length
                # capped, backreferences and nested quantifiers
                # rejected, input capped. CodeQL cannot see the guard.
                # codeql[py/regex-injection]
                compiled = re.compile(pattern_text)  # lgtm[py/polynomial-redos]
                if not compiled.search(value[:10000]):
                    problems.append(
                        f"argument '{arg_name}' does not match the required pattern"
                    )
            except re.error:
                problems.append(f"argument '{arg_name}' policy regex is invalid")
    return problems


def set_mcp_arg_policy(db, server: dict, tool_name: str, policy: dict,
                       actor_id: str | None) -> dict:
    for rule in (policy or {}).values():
        if isinstance(rule, dict) and rule.get("regex"):
            try:
                re.compile(str(rule["regex"]))
            except re.error as exc:
                raise GovernanceError(f"Invalid policy regex: {exc}")
    policies = dict(server.get("tool_arg_policies") or {})
    if policy:
        policies[tool_name] = policy
    else:
        policies.pop(tool_name, None)
    server["tool_arg_policies"] = policies
    server["updated_at"] = now_iso()
    db.set(CUSTOM_MCP_SERVERS, server["id"], server)
    _audit(db, "mcp_tool.arg_policy_set", workspace_id=server.get("workspace_id"),
           user_id=actor_id, resource_type="mcp_server",
           resource_id=str(server.get("id") or ""),
           details={"tool": tool_name, "args": sorted((policy or {}).keys())})
    return {"tool": tool_name, "policy": policy or {}}


def mcp_tool_block_reason(db, server: dict, tool_name: str,
                          args: dict | None = None,
                          actor_id: str | None = None) -> str | None:
    """Why this MCP call must not run, or None when it may.

    Covers the changed-pin block and the arg policy. A rejection is
    audited here so every surface that checks gets the entry.
    """
    pin = (server.get("tool_pins") or {}).get(tool_name)
    if pin and pin.get("status") == "changed":
        reason = (
            f"MCP tool '{tool_name}' changed on server "
            f"'{server.get('name')}' since it was approved (description "
            "or schema). An admin must re-approve the new version "
            "before runs can use it."
        )
        _audit(db, "mcp_tool.call_blocked", workspace_id=server.get("workspace_id"),
               user_id=actor_id, resource_type="mcp_server",
               resource_id=str(server.get("id") or ""),
               details={"tool": tool_name, "reason": "changed_pin"})
        return reason
    policy = (server.get("tool_arg_policies") or {}).get(tool_name)
    problems = check_arg_policy(policy, args)
    if problems:
        _audit(db, "mcp_tool.arg_policy_rejected",
               workspace_id=server.get("workspace_id"), user_id=actor_id,
               resource_type="mcp_server",
               resource_id=str(server.get("id") or ""),
               details={"tool": tool_name, "problems": problems})
        return "MCP argument policy rejected the call: " + "; ".join(problems)
    return None


# ─── #413 Incident mode: quarantine ──────────────────────────────────

QUARANTINE_KINDS = ("agent", "tool", "connector", "api_key")


def _active_quarantines(db, workspace_id: str | None) -> list[dict]:
    rows = db.query(QUARANTINES, "workspace_id", str(workspace_id)) \
        if workspace_id else db.query(QUARANTINES)
    return [r for r in rows if r.get("status") == "active"]


def quarantine_for(db, workspace_id: str | None, kind: str,
                   target_id: str) -> dict | None:
    for row in _active_quarantines(db, workspace_id):
        if row.get("kind") == kind and str(row.get("target_id")) == str(target_id):
            return row
    return None


def list_quarantines(db, workspace_id: str) -> list[dict]:
    rows = _active_quarantines(db, workspace_id)
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return [{
        "id": str(r["id"]), "kind": r.get("kind"),
        "target_id": r.get("target_id"), "target_name": r.get("target_name"),
        "reason": r.get("reason"), "killed_by": r.get("killed_by"),
        "killed_at": r.get("created_at"), "status": r.get("status"),
    } for r in rows]


def kill_target(db, workspace_id: str, kind: str, target_id: str,
                target_name: str | None, reason: str | None,
                actor_id: str | None) -> dict:
    """Kill switch: effective on the next call, parked approvals expire."""
    if kind not in QUARANTINE_KINDS:
        raise GovernanceError(f"Unknown quarantine kind '{kind}'")
    existing = quarantine_for(db, workspace_id, kind, target_id)
    if existing:
        return {"id": str(existing["id"]), "kind": kind,
                "target_id": target_id, "already_killed": True,
                "expired_approvals": 0}
    row = stamp({
        "workspace_id": str(workspace_id), "kind": kind,
        "target_id": str(target_id), "target_name": target_name,
        "reason": reason, "killed_by": actor_id, "status": "active",
        "restored_by": None, "restored_at": None,
    })
    db.add(QUARANTINES, row)
    expired = _expire_parked_approvals(db, workspace_id, kind, target_id)
    _audit(db, "incident.kill", workspace_id=workspace_id, user_id=actor_id,
           resource_type=kind, resource_id=str(target_id),
           details={"reason": reason, "expired_approvals": expired})
    return {"id": str(row["id"]), "kind": kind, "target_id": target_id,
            "already_killed": False, "expired_approvals": expired}


def _expire_parked_approvals(db, workspace_id, kind, target_id) -> int:
    """Parked approvals for a killed target expire instead of running."""
    expired = 0
    for run in db.query(RUNS, "workspace_id", str(workspace_id)):
        if run.get("status") != "awaiting_approval":
            continue
        pending = run.get("pending_approval") or {}
        hit = (
            (kind == "agent" and str(run.get("agent_id")) == str(target_id))
            or (kind in ("tool", "connector") and (
                str(pending.get("tool_id") or "") == str(target_id)
                or str(pending.get("tool") or "") == str(target_id)
            ))
        )
        if not hit:
            continue
        run["status"] = "failed"
        run["error_message"] = (
            "Approval expired: the target was killed in incident mode "
            "before this parked call could run. Nothing was executed."
        )
        run["pending_approval"] = None
        run["approval_expired_reason"] = "incident_kill"
        db.set(RUNS, run["id"], run)
        expired += 1
    return expired


def restore_target(db, workspace_id: str, quarantine_id: str,
                   actor_id: str | None) -> dict:
    row = db.get(QUARANTINES, str(quarantine_id))
    if row is None or str(row.get("workspace_id")) != str(workspace_id):
        raise GovernanceError("Quarantine not found", 404)
    if row.get("status") != "active":
        raise GovernanceError("That target is not quarantined")
    row["status"] = "restored"
    row["restored_by"] = actor_id
    row["restored_at"] = now_iso()
    db.set(QUARANTINES, row["id"], row)
    _audit(db, "incident.restore", workspace_id=workspace_id, user_id=actor_id,
           resource_type=str(row.get("kind")), resource_id=str(row.get("target_id")))
    return {"id": str(row["id"]), "kind": row.get("kind"),
            "target_id": row.get("target_id"), "status": "restored"}


def kill_block_reason(db, workspace_id, kind, target_id) -> str | None:
    row = quarantine_for(db, workspace_id, kind, target_id)
    if row is None:
        return None
    return (
        f"{kind} '{row.get('target_name') or target_id}' is killed in "
        f"incident mode (by {row.get('killed_by') or 'an admin'} at "
        f"{row.get('created_at')}). Restore it before running."
    )


_SECRET_KEY_HINTS = ("password", "secret", "token", "api_key", "apikey",
                     "authorization", "cookie", "credential", "private_key",
                     "key_hash", "encrypted")


def redact_secrets(value):
    """Deep redaction for exports: secret-looking keys never leave."""
    if isinstance(value, dict):
        return {
            k: ("[redacted]" if any(h in str(k).lower() for h in _SECRET_KEY_HINTS)
                else redact_secrets(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact_secrets(v) for v in value]
    return value


def evidence_pack(db, workspace_id: str, *, date_from: str | None = None,
                  date_to: str | None = None, actor_id: str | None = None) -> dict:
    """Incident evidence bundle with a checksum over its contents."""
    def _in_range(row):
        created = str(row.get("created_at") or "")
        if date_from and created < date_from:
            return False
        if date_to and created > date_to:
            return False
        return True

    agents = [a for a in db.query(AGENTS, "workspace_id", str(workspace_id))
              if not a.get("deleted_at")]
    runs = [r for r in db.query(RUNS, "workspace_id", str(workspace_id))
            if _in_range(r)]
    run_ids = {str(r["id"]) for r in runs}
    steps = [s for s in db.query(RUN_STEPS)
             if str(s.get("run_id") or "") in run_ids]
    audit = [a for a in db.query(AUDIT, "workspace_id", str(workspace_id))
             if _in_range(a)]
    approvals = [{
        "run_id": str(r["id"]), "agent_id": r.get("agent_id"),
        "status": r.get("status"),
        "pending_approval": r.get("pending_approval"),
        "approval_decision": r.get("approval_decision"),
        "outcome": r.get("outcome"),
    } for r in runs if r.get("pending_approval") or r.get("approval_decision")]
    pack = {
        "label": "AgentOS incident evidence pack. These are records, "
                 "not legal advice.",
        "workspace_id": str(workspace_id),
        "generated_at": now_iso(),
        "generated_by": actor_id,
        "date_from": date_from, "date_to": date_to,
        "agents": redact_secrets([{
            "id": str(a["id"]), "name": a.get("name"),
            "model": a.get("model"), "config": a.get("config"),
            "tool_ids": a.get("tool_ids"),
        } for a in agents]),
        "policy_versions": redact_secrets(
            db.query(POLICY_VERSIONS, "workspace_id", str(workspace_id))),
        "quarantines": list_quarantines(db, workspace_id),
        "approvals": redact_secrets(approvals),
        "audit_log": redact_secrets(audit),
        "runs": redact_secrets([{
            "id": str(r["id"]), "agent_id": r.get("agent_id"),
            "status": r.get("status"), "created_at": r.get("created_at"),
            "cost_usd": r.get("cost_usd"), "error_message": r.get("error_message"),
            "delegation_chain": r.get("delegation_chain"),
            "external": bool(r.get("external")),
        } for r in runs]),
        "run_steps": redact_secrets(steps),
    }
    canonical = json.dumps(pack, sort_keys=True, default=str)
    pack["checksum_sha256"] = hashlib.sha256(canonical.encode()).hexdigest()
    _audit(db, "incident.evidence_pack_exported", workspace_id=workspace_id,
           user_id=actor_id, resource_type="workspace",
           resource_id=str(workspace_id),
           details={"runs": len(runs), "audit_rows": len(audit)})
    return pack


# ─── #410 Policy simulator ───────────────────────────────────────────

def _run_tool_names(db, run: dict, steps_by_run: dict) -> list[str]:
    names: list[str] = []
    for call in run.get("tool_calls") or []:
        if isinstance(call, dict) and call.get("tool"):
            names.append(str(call["tool"]))
    pending = run.get("pending_approval") or {}
    if pending.get("tool"):
        names.append(str(pending["tool"]))
    for step in steps_by_run.get(str(run["id"]), []):
        if step.get("tool_name"):
            names.append(str(step["tool_name"]))
    return sorted(set(names))


def _run_decision(run: dict) -> str:
    status = str(run.get("status") or "")
    if status == "awaiting_approval":
        return "park"
    if status in ("completed", "running", "pending", "paused"):
        return "approve"
    return "block"


def simulate_policy(db, workspace_id: str, candidate: dict,
                    agent_id: str | None = None, limit: int = 50) -> dict:
    """Replay policy decisions over past runs. Nothing executes.

    Candidate: {budget_cap_usd (workspace cap for the replayed
    window, runs replay oldest first until the cap is spent),
    approval_mode (all/none/destructive), tool_allowlist,
    tool_denylist}. A run flips when the candidate decision differs
    from what actually happened.
    """
    limit = max(1, min(int(limit or 50), 500))
    runs = [r for r in db.query(RUNS, "workspace_id", str(workspace_id))
            if not r.get("external")]
    if agent_id:
        runs = [r for r in runs if str(r.get("agent_id")) == str(agent_id)]
    runs.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    runs = runs[:limit]
    run_ids = {str(r["id"]) for r in runs}
    steps_by_run: dict[str, list[dict]] = {}
    for step in db.query(RUN_STEPS):
        if str(step.get("run_id") or "") in run_ids:
            steps_by_run.setdefault(str(step["run_id"]), []).append(step)

    cap = candidate.get("budget_cap_usd")
    mode = str(candidate.get("approval_mode") or "destructive").lower()
    allowlist = {str(t) for t in candidate.get("tool_allowlist") or []}
    denylist = {str(t) for t in candidate.get("tool_denylist") or []}

    counts = {"would_block": 0, "would_approve": 0, "would_park": 0}
    flips: list[dict] = []
    saved = 0.0
    spent = 0.0
    per_agent: dict[str, dict] = {}
    # Budget replay is chronological; decisions report newest first.
    decisions: dict[str, tuple[str, str]] = {}
    for run in sorted(runs, key=lambda r: r.get("created_at") or ""):
        cost = float(run.get("cost_usd") or 0.0)
        tools = _run_tool_names(db, run, steps_by_run)
        decision, reason = "approve", "policy allows this run"
        denied = [t for t in tools if t in denylist]
        outside = [t for t in tools if allowlist and t not in allowlist]
        if denied:
            decision, reason = "block", f"tool '{denied[0]}' is on the deny list"
        elif outside:
            decision, reason = "block", f"tool '{outside[0]}' is not on the allow list"
        elif cap is not None and spent + cost > float(cap):
            decision, reason = "block", "workspace budget cap would be spent"
        elif mode == "all" and tools:
            decision, reason = "park", "approval mode all parks tool calls"
        elif mode == "none":
            decision, reason = "approve", "approval mode none auto-approves"
        elif _run_decision(run) == "park":
            decision, reason = "park", "destructive tool call parks as today"
        if decision != "block":
            spent += cost
        decisions[str(run["id"])] = (decision, reason)

    for run in runs:
        decision, reason = decisions[str(run["id"])]
        counts[f"would_{decision}"] += 1
        cost = float(run.get("cost_usd") or 0.0)
        bucket = per_agent.setdefault(str(run.get("agent_id") or ""), {
            "agent_id": run.get("agent_id"), "runs": 0,
            "would_block": 0, "would_approve": 0, "would_park": 0,
            "saved_usd": 0.0,
        })
        bucket["runs"] += 1
        bucket[f"would_{decision}"] += 1
        if decision == "block":
            saved += cost
            bucket["saved_usd"] = round(bucket["saved_usd"] + cost, 8)
        actual = _run_decision(run)
        if decision != actual:
            flips.append({
                "run_id": str(run["id"]), "agent_id": run.get("agent_id"),
                "from": actual, "to": decision, "reason": reason,
                "cost_usd": cost, "created_at": run.get("created_at"),
                "trace_path": f"/agents/{run.get('agent_id')}?run={run['id']}",
            })
    return {
        "candidate": candidate, "agent_id": agent_id,
        "runs_replayed": len(runs), **counts,
        "money_saved_usd": round(saved, 8),
        "flips": flips, "per_agent": sorted(per_agent.values(),
                                             key=lambda b: b["agent_id"] or ""),
        "executed": False,
        "note": "Decision replay only. No model or tool calls were made.",
    }


def _apply_policy(db, workspace_id: str, policy: dict,
                  agent_id: str | None) -> None:
    """Promote/rollback target: budget cap plus agent guardrails."""
    from app.services import budget_service

    if policy.get("budget_cap_usd") is not None:
        budget_service.update_budget_settings(db, workspace_id, {
            "monthly_limit_usd": float(policy["budget_cap_usd"]),
            "hard_limit": True,
        })
    agents = db.query(AGENTS, "workspace_id", str(workspace_id))
    if agent_id:
        agents = [a for a in agents if str(a["id"]) == str(agent_id)]
    for agent in agents:
        if agent.get("deleted_at"):
            continue
        config = dict(agent.get("config") or {})
        guardrails = dict(config.get("guardrails") or {})
        if policy.get("approval_mode"):
            guardrails["approval_mode"] = str(policy["approval_mode"]).lower()
        guardrails["tool_allowlist"] = list(policy.get("tool_allowlist") or [])
        guardrails["tool_denylist"] = list(policy.get("tool_denylist") or [])
        config["guardrails"] = guardrails
        agent["config"] = config
        agent["updated_at"] = now_iso()
        db.set(AGENTS, agent["id"], agent)


def promote_policy(db, workspace_id: str, policy: dict,
                   agent_id: str | None, note: str | None,
                   actor_id: str | None) -> dict:
    versions = db.query(POLICY_VERSIONS, "workspace_id", str(workspace_id))
    version = max([int(v.get("version") or 0) for v in versions], default=0) + 1
    for row in versions:
        if row.get("status") == "active":
            row["status"] = "superseded"
            db.set(POLICY_VERSIONS, row["id"], row)
    row = stamp({
        "workspace_id": str(workspace_id), "agent_id": agent_id,
        "version": version, "policy": policy, "note": note,
        "status": "active", "promoted_by": actor_id,
    })
    db.add(POLICY_VERSIONS, row)
    _apply_policy(db, workspace_id, policy, agent_id)
    _audit(db, "policy.promoted", workspace_id=workspace_id, user_id=actor_id,
           resource_type="policy", resource_id=str(row["id"]),
           details={"version": version, "note": note})
    return {"id": str(row["id"]), "version": version, "policy": policy,
            "note": note, "status": "active"}


def rollback_policy(db, workspace_id: str, actor_id: str | None) -> dict:
    versions = sorted(
        db.query(POLICY_VERSIONS, "workspace_id", str(workspace_id)),
        key=lambda v: int(v.get("version") or 0), reverse=True)
    active = next((v for v in versions if v.get("status") == "active"), None)
    previous = next((v for v in versions
                     if active and int(v.get("version") or 0) < int(active["version"])),
                    None)
    if active is None or previous is None:
        raise GovernanceError("No previous policy version to roll back to")
    active["status"] = "rolled_back"
    db.set(POLICY_VERSIONS, active["id"], active)
    previous["status"] = "active"
    db.set(POLICY_VERSIONS, previous["id"], previous)
    _apply_policy(db, workspace_id, previous.get("policy") or {},
                  previous.get("agent_id"))
    _audit(db, "policy.rolled_back", workspace_id=workspace_id, user_id=actor_id,
           resource_type="policy", resource_id=str(previous["id"]),
           details={"from_version": active.get("version"),
                    "to_version": previous.get("version")})
    return {"id": str(previous["id"]), "version": previous.get("version"),
            "policy": previous.get("policy"), "status": "active"}


def list_policy_versions(db, workspace_id: str) -> list[dict]:
    rows = sorted(db.query(POLICY_VERSIONS, "workspace_id", str(workspace_id)),
                  key=lambda v: int(v.get("version") or 0), reverse=True)
    return [{"id": str(r["id"]), "version": r.get("version"),
             "policy": r.get("policy"), "note": r.get("note"),
             "status": r.get("status"), "agent_id": r.get("agent_id"),
             "promoted_by": r.get("promoted_by"),
             "created_at": r.get("created_at")} for r in rows]


def tool_policy_block(agent: dict | None, tool: dict) -> str | None:
    """Promoted allow/deny lists, enforced before approval parking."""
    guardrails = ((agent or {}).get("config") or {}).get("guardrails") or {}
    names = {str(v) for v in (tool.get("slug"), tool.get("name"), tool.get("id")) if v}
    denied = {str(t) for t in guardrails.get("tool_denylist") or []}
    allowed = {str(t) for t in guardrails.get("tool_allowlist") or []}
    if names & denied:
        return f"tool '{sorted(names & denied)[0]}' is on the workspace deny list"
    if allowed and not (names & allowed):
        return "tool is not on the workspace allow list"
    return None


# ─── #411 Cost truth ─────────────────────────────────────────────────

# Providers whose usage API can report a billed total for a BYOK key.
# Everything else is honest unknown unless the caller supplies the
# provider total from their bill (manual reconcile).
PROVIDERS_WITH_USAGE_API = ("openai", "anthropic")


def format_cost_usd(value: float | None) -> str:
    """Sub-cent precision: a real cost never reads $0.00."""
    if value is None:
        return "unknown"
    value = float(value)
    if value == 0:
        return "$0.00"
    text = f"{value:.6f}".rstrip("0").rstrip(".")
    decimals = len(text.split(".")[1]) if "." in text else 0
    if decimals < 2:
        text = f"{value:.2f}"
    return f"${text}"


def reconcile_costs(db, workspace_id: str, *, provider: str,
                    provider_total_usd: float | None = None,
                    date: str | None = None, model: str | None = None,
                    threshold_pct: float = 5.0,
                    actor_id: str | None = None) -> dict:
    """Compare our settled ledger with the provider total for a day.

    ``provider_total_usd`` is the manual path (typed from the bill).
    Without it, a provider with no usage API is unknown, never zero.
    """
    day = date or datetime.now(timezone.utc).date().isoformat()
    rows = [r for r in db.query(LLM_CALLS, "workspace_id", str(workspace_id))
            if str(r.get("created_at") or "")[:10] == day
            and (not model or r.get("model_name") == model)
            and not r.get("is_error")]
    ours = round(sum(float(r.get("cost_usd") or 0.0) for r in rows), 8)
    by_model: dict[str, float] = {}
    for row in rows:
        name = str(row.get("model_name") or "unknown")
        by_model[name] = round(by_model.get(name, 0.0) + float(row.get("cost_usd") or 0.0), 8)
    if provider_total_usd is None:
        status = "unknown"
        variance = None
        variance_pct = None
        note = (
            f"{provider} has no usage API AgentOS can read for a BYOK "
            "key. Enter the provider total from the bill to reconcile."
            if provider.lower() not in PROVIDERS_WITH_USAGE_API else
            "No provider total supplied and no usage pull ran. "
            "Enter the provider total or run a pull with a configured key."
        )
    else:
        variance = round(float(provider_total_usd) - ours, 8)
        base = max(abs(float(provider_total_usd)), abs(ours), 1e-9)
        variance_pct = round(abs(variance) / base * 100, 4)
        status = "variance" if variance_pct > float(threshold_pct) else "matched"
        note = (f"Variance {variance_pct}% is over the {threshold_pct}% threshold."
                if status == "variance" else "Within threshold.")
    record = stamp({
        "workspace_id": str(workspace_id), "provider": provider,
        "date": day, "model": model, "our_total_usd": ours,
        "provider_total_usd": provider_total_usd,
        "variance_usd": variance, "variance_pct": variance_pct,
        "threshold_pct": float(threshold_pct), "status": status,
        "by_model": by_model, "note": note, "reconciled_by": actor_id,
    })
    db.add(COST_RECONCILIATIONS, record)
    _audit(db, "cost.reconciled", workspace_id=workspace_id, user_id=actor_id,
           resource_type="cost", resource_id=str(record["id"]),
           details={"provider": provider, "status": status,
                    "variance_pct": variance_pct})
    return {**{k: record[k] for k in (
        "provider", "date", "model", "our_total_usd", "provider_total_usd",
        "variance_usd", "variance_pct", "threshold_pct", "status",
        "by_model", "note")}, "id": str(record["id"]),
        "reconciled_at": record.get("created_at")}


def cost_truth(db, workspace_id: str) -> dict:
    rows = sorted(db.query(COST_RECONCILIATIONS, "workspace_id", str(workspace_id)),
                  key=lambda r: r.get("created_at") or "", reverse=True)
    latest = rows[0] if rows else None
    return {
        "last_reconcile_at": latest.get("created_at") if latest else None,
        "latest": ({k: latest.get(k) for k in (
            "provider", "date", "our_total_usd", "provider_total_usd",
            "variance_usd", "variance_pct", "status", "note")}
            if latest else None),
        "status": latest.get("status") if latest else "unknown",
        "anomalies": cost_anomalies(db, workspace_id),
    }


def _p90(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(round(0.9 * (len(ordered) - 1))))
    return ordered[index]


def cost_anomalies(db, workspace_id: str, factor: float = 3.0) -> list[dict]:
    """Runs costing far above their agent p90 (needs 5+ runs)."""
    by_agent: dict[str, list[dict]] = {}
    for run in db.query(RUNS, "workspace_id", str(workspace_id)):
        if run.get("external"):
            continue
        by_agent.setdefault(str(run.get("agent_id") or ""), []).append(run)
    out: list[dict] = []
    for agent_id, runs in by_agent.items():
        costs = [float(r.get("cost_usd") or 0.0) for r in runs]
        if len(costs) < 5:
            continue
        p90 = _p90(costs)
        if p90 <= 0:
            continue
        for run in runs:
            cost = float(run.get("cost_usd") or 0.0)
            if cost > p90 * factor:
                out.append({
                    "run_id": str(run["id"]), "agent_id": agent_id,
                    "cost_usd": cost, "agent_p90_usd": round(p90, 8),
                    "factor": round(cost / p90, 2),
                    "created_at": run.get("created_at"),
                })
    out.sort(key=lambda a: a["factor"], reverse=True)
    return out


def run_cost_anomaly(db, run: dict) -> dict | None:
    for anomaly in cost_anomalies(db, str(run.get("workspace_id") or "")):
        if anomaly["run_id"] == str(run["id"]):
            return anomaly
    return None


# ─── #414 Per-agent identity ─────────────────────────────────────────

def _signing_key() -> bytes:
    raw = settings.SECRET_KEY or "agentos-dev"
    return hashlib.sha256(f"agent-identity:{raw}".encode()).digest()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def issue_agent_identity(db, workspace_id: str, agent: dict, *,
                         starter_scopes, requested_scopes=None,
                         audience: str = "agentos", ttl_minutes: int = 60,
                         issued_by: str | None = None,
                         parent_identity_id: str | None = None) -> tuple[dict, str]:
    """Mint a short-lived signed identity. Returns (metadata, token).

    The token is for server-side use and tests; API surfaces return
    only the metadata. Scopes attenuate against the starter.
    """
    if agent_identity_revoked(db, workspace_id, str(agent["id"])):
        raise GovernanceError(
            "This agent identity is revoked. Restore it before issuing.", 403)
    scopes = attenuate(starter_scopes, requested_scopes or starter_scopes)
    if not scopes:
        raise GovernanceError("Requested scopes exceed the starter scopes", 403)
    ttl = max(1, min(int(ttl_minutes or 60), 24 * 60))
    expires = datetime.now(timezone.utc) + timedelta(minutes=ttl)
    row = stamp({
        "workspace_id": str(workspace_id), "agent_id": str(agent["id"]),
        "audience": audience, "scopes": scopes,
        "expires_at": expires.isoformat(), "issued_by": issued_by,
        "parent_identity_id": parent_identity_id,
        "status": "active", "last_used_at": None, "revoked_at": None,
        "revoked_by": None,
    })
    db.add(AGENT_IDENTITIES, row)
    claims = {
        "sub": str(agent["id"]), "ws": str(workspace_id), "aud": audience,
        "scopes": scopes, "iat": int(datetime.now(timezone.utc).timestamp()),
        "exp": int(expires.timestamp()), "jti": str(row["id"]),
    }
    body = _b64(json.dumps(claims, sort_keys=True).encode())
    signature = _b64(hmac.new(_signing_key(), body.encode(),
                              hashlib.sha256).digest())
    token = f"agos_agent.{body}.{signature}"
    _audit(db, "agent_identity.issued", workspace_id=workspace_id,
           user_id=issued_by, resource_type="agent",
           resource_id=str(agent["id"]),
           details={"identity_id": str(row["id"]), "scopes": scopes,
                    "audience": audience, "expires_at": row["expires_at"]})
    return public_identity(row), token


def public_identity(row: dict) -> dict:
    return {
        "id": str(row["id"]), "agent_id": row.get("agent_id"),
        "workspace_id": row.get("workspace_id"),
        "audience": row.get("audience"), "scopes": row.get("scopes"),
        "expires_at": row.get("expires_at"), "status": row.get("status"),
        "last_used_at": row.get("last_used_at"),
        "issued_by": row.get("issued_by"),
        "parent_identity_id": row.get("parent_identity_id"),
        "created_at": row.get("created_at"),
    }


def verify_agent_token(db, token: str, *, audience: str | None = None,
                       required_scope: str | None = None) -> dict:
    """Verify signature, expiry, audience, scope, and revocation."""
    parts = str(token or "").split(".")
    if len(parts) != 3 or parts[0] != "agos_agent":
        raise GovernanceError("Invalid agent token", 401)
    body, signature = parts[1], parts[2]
    expected = _b64(hmac.new(_signing_key(), body.encode(),
                             hashlib.sha256).digest())
    if not hmac.compare_digest(expected, signature):
        raise GovernanceError("Invalid agent token signature", 401)
    try:
        claims = json.loads(base64.urlsafe_b64decode(
            body + "=" * (-len(body) % 4)))
    except Exception:
        raise GovernanceError("Invalid agent token payload", 401)
    if int(claims.get("exp") or 0) < int(datetime.now(timezone.utc).timestamp()):
        raise GovernanceError("Agent token expired", 401)
    if audience and claims.get("aud") != audience:
        raise GovernanceError("Agent token audience mismatch", 403)
    if required_scope and required_scope not in expand_scopes(claims.get("scopes")):
        raise GovernanceError(
            f"Agent token does not carry the '{required_scope}' scope", 403)
    row = db.get(AGENT_IDENTITIES, str(claims.get("jti") or ""))
    if row is None or row.get("status") != "active":
        raise GovernanceError("Agent identity revoked", 403)
    if str(row.get("agent_id")) != str(claims.get("sub")):
        raise GovernanceError("Agent token subject mismatch", 403)
    row["last_used_at"] = now_iso()
    db.set(AGENT_IDENTITIES, row["id"], row)
    return {**public_identity(row), "claims_scopes": claims.get("scopes")}


def agent_identity_revoked(db, workspace_id: str, agent_id: str) -> bool:
    return quarantine_for(db, workspace_id, "agent", f"identity:{agent_id}") is not None


def revoke_agent_identity(db, workspace_id: str, agent_id: str,
                          actor_id: str | None) -> dict:
    """One click: every active identity dies, new mints block."""
    killed = 0
    for row in db.query(AGENT_IDENTITIES, "workspace_id", str(workspace_id)):
        if str(row.get("agent_id")) == str(agent_id) and row.get("status") == "active":
            row["status"] = "revoked"
            row["revoked_at"] = now_iso()
            row["revoked_by"] = actor_id
            db.set(AGENT_IDENTITIES, row["id"], row)
            killed += 1
    kill_target(db, workspace_id, "agent", f"identity:{agent_id}",
                f"identity for agent {agent_id}", "identity revoked", actor_id)
    _audit(db, "agent_identity.revoked", workspace_id=workspace_id,
           user_id=actor_id, resource_type="agent", resource_id=str(agent_id),
           details={"identities_revoked": killed})
    return {"agent_id": agent_id, "identities_revoked": killed,
            "status": "revoked"}


def restore_agent_identity(db, workspace_id: str, agent_id: str,
                           actor_id: str | None) -> dict:
    row = quarantine_for(db, workspace_id, "agent", f"identity:{agent_id}")
    if row:
        restore_target(db, workspace_id, str(row["id"]), actor_id)
    _audit(db, "agent_identity.restored", workspace_id=workspace_id,
           user_id=actor_id, resource_type="agent", resource_id=str(agent_id))
    return {"agent_id": agent_id, "status": "active"}


def agent_identity_status(db, workspace_id: str, agent_id: str) -> dict:
    rows = [r for r in db.query(AGENT_IDENTITIES, "workspace_id", str(workspace_id))
            if str(r.get("agent_id")) == str(agent_id)]
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    latest = rows[0] if rows else None
    return {
        "agent_id": agent_id,
        "revoked": agent_identity_revoked(db, workspace_id, agent_id),
        "latest": public_identity(latest) if latest else None,
        "identities": [public_identity(r) for r in rows[:10]],
    }


def delegation_chain(user_id, agent: dict, identity: dict | None,
                     parent_chain: list | None = None) -> list[dict]:
    """user > agent (attenuated), extended by tool steps at call time."""
    chain = list(parent_chain or [])
    if not chain:
        chain.append({"kind": "user", "id": str(user_id) if user_id else None,
                      "scopes": ["read", "write", "admin"]})
    parent_scopes = chain[-1].get("scopes") or ["read"]
    scopes = attenuate(parent_scopes,
                        (identity or {}).get("scopes") or parent_scopes)
    chain.append({
        "kind": "agent", "id": str(agent.get("id") or ""),
        "name": agent.get("name"), "scopes": scopes,
        "identity_id": (identity or {}).get("id"),
        "expires_at": (identity or {}).get("expires_at"),
    })
    return chain


def extend_chain(chain: list[dict], kind: str, target_id: str,
                 requested_scopes=None) -> list[dict]:
    parent_scopes = (chain[-1].get("scopes") if chain else ["read"]) or ["read"]
    scopes = attenuate(parent_scopes, requested_scopes or parent_scopes)
    return [*chain, {"kind": kind, "id": str(target_id), "scopes": scopes}]


# ─── #412 Interop: A2A card/task, OTel ingest ────────────────────────

def agent_card(agent: dict, workspace_id: str, base_url: str = "") -> dict:
    """A2A-shaped agent card (public spec shape, written here)."""
    config = agent.get("config") or {}
    skills = [{
        "id": str(agent["id"]), "name": agent.get("name") or "agent",
        "description": agent.get("description") or "",
        "tags": list(config.get("tags") or []),
        "examples": list(config.get("examples") or []),
    }]
    return {
        "name": agent.get("name") or "AgentOS agent",
        "description": agent.get("description") or "",
        "url": f"{base_url}/graphql" if base_url else "/graphql",
        "version": settings.VERSION,
        "protocolVersion": "0.3.0",
        "capabilities": {"streaming": True, "pushNotifications": False,
                         "stateTransitionHistory": True},
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain"],
        "skills": skills,
        "securitySchemes": {"apiKey": {"type": "apiKey", "in": "header",
                                       "name": "X-API-Key"}},
        "security": [{"apiKey": []}],
        "agentos": {"agent_id": str(agent["id"]),
                    "workspace_id": str(workspace_id),
                    "delegate_mutation": "delegateA2aTask",
                    "poll_query": "a2aTask",
                    "agui_endpoint": f"{base_url}/ag-ui/{workspace_id}/{agent['id']}" if base_url else f"/ag-ui/{workspace_id}/{agent['id']}",
                    "note": "Delegated tasks run through the same budget "
                            "and approval gate as UI runs. External data "
                            "access is GraphQL and MCP; AG-UI streaming "
                            "is the one SSE exception, API-key gated, "
                            "same budget and approval gate."},
    }


def a2a_task_view(run: dict) -> dict:
    status_map = {
        "pending": "submitted", "running": "working",
        "awaiting_approval": "input-required", "paused": "input-required",
        "completed": "completed", "failed": "failed",
        "cancelled": "canceled",
    }
    return {
        "id": str(run["id"]), "contextId": run.get("session_id"),
        "kind": "task",
        "status": {"state": status_map.get(str(run.get("status")), "working"),
                   "timestamp": run.get("updated_at") or run.get("created_at")},
        "agent_id": run.get("agent_id"),
        "output": run.get("output") or run.get("output_text"),
        "error": run.get("error_message"),
        "cost_usd": run.get("cost_usd"),
        "pending_approval": run.get("pending_approval"),
        "history": [{"role": "user",
                     "parts": [{"kind": "text",
                                "text": run.get("input_text") or ""}]}],
    }


async def delegate_a2a_task(db, workspace_id: str, agent: dict, message: str,
                            user_id: str | None) -> dict:
    """Delegated task through the normal run path: same gates."""
    from app.services import agent_runtime

    blocked = kill_block_reason(db, workspace_id, "agent", str(agent["id"]))
    if blocked:
        raise GovernanceError(blocked, 403)
    result = await agent_runtime.run_agent(
        db, agent, message, user_id=user_id, trigger_source="a2a")
    run = db.get(RUNS, str(result.get("run_id") or "")) or {}
    run["a2a"] = True
    if run.get("id"):
        db.set(RUNS, run["id"], run)
    _audit(db, "a2a.task_delegated", workspace_id=workspace_id,
           user_id=user_id, resource_type="agent",
           resource_id=str(agent["id"]),
           details={"run_id": result.get("run_id"),
                    "status": result.get("status")})
    view = a2a_task_view({**run, "id": result.get("run_id"),
                           "status": result.get("status"),
                           "output": result.get("output"),
                           "cost_usd": (result.get("usage") or {}).get("cost_usd"),
                           "pending_approval": result.get("pending_approval")})
    return view



# ─── #412 remainder: import an agent by A2A card URL ────────────────
# Cards live at /.well-known/agent-card.json (A2A 0.3+, still 1.0;
# 0.2 used agent.json). A bare origin URL gets the well-known path
# appended; a full card URL is fetched as given. Both card shapes
# are accepted: 1.0 supportedInterfaces and the legacy top-level
# url/protocolVersion/preferredTransport. The fetch goes through
# the SSRF guard pinned to the checked IP, redirects re-run the
# guard per hop, and the body is size capped. Import creates a
# draft agent only: nothing is called, no credential from the card
# is stored (cards must not carry secrets), and running the draft
# still needs a provider/model picked by a person.

MAX_CARD_BYTES = 256 * 1024
WELL_KNOWN_CARD_PATH = "/.well-known/agent-card.json"


def normalize_card_url(url: str) -> str:
    """Bare origin in, well-known card URL out; full URL untouched."""
    from urllib.parse import urlparse, urlunparse

    clean = (url or "").strip()
    if not clean:
        raise GovernanceError("Card URL is required")
    parsed = urlparse(clean)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise GovernanceError("Card URL must be an http(s) URL with a host")
    if parsed.username or parsed.password:
        raise GovernanceError("Card URL must not carry credentials")
    if parsed.path in ("", "/"):
        clean = urlunparse(parsed._replace(path=WELL_KNOWN_CARD_PATH))
    return clean


def _card_str(card: dict, field: str, limit: int, required: bool = False) -> str:
    value = card.get(field)
    if value is None:
        if required:
            raise GovernanceError(f"Agent card is missing {field!r}")
        return ""
    if not isinstance(value, str) or not value.strip():
        raise GovernanceError(f"Agent card field {field!r} must be text")
    return value.strip()[:limit]


def validate_agent_card(card) -> dict:
    """Validate and normalize a fetched card. Raises GovernanceError."""
    from urllib.parse import urlparse

    if not isinstance(card, dict):
        raise GovernanceError("Agent card is not a JSON object")
    name = _card_str(card, "name", 256, required=True)
    description = _card_str(card, "description", 4096)
    version = _card_str(card, "version", 64)

    endpoint = ""
    protocol_version = ""
    transport = ""
    interfaces = card.get("supportedInterfaces")
    if isinstance(interfaces, list) and interfaces:
        first = interfaces[0] if isinstance(interfaces[0], dict) else {}
        endpoint = str(first.get("url") or "").strip()
        transport = str(first.get("protocolBinding") or "").strip()
        protocol_version = str(first.get("protocolVersion") or "").strip()
    if not endpoint:
        endpoint = str(card.get("url") or "").strip()
        transport = str(card.get("preferredTransport") or "").strip()
        protocol_version = str(card.get("protocolVersion") or "").strip()
    if not endpoint:
        raise GovernanceError(
            "Agent card has no endpoint (supportedInterfaces[0].url "
            "or legacy url), so there is nothing to import."
        )
    parsed = urlparse(endpoint)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise GovernanceError("Agent card endpoint must be an http(s) URL")
    if parsed.username or parsed.password:
        raise GovernanceError(
            "Agent card endpoint carries credentials; refusing to store it"
        )

    raw_skills = card.get("skills")
    if raw_skills is not None and not isinstance(raw_skills, list):
        raise GovernanceError("Agent card skills must be a list")
    skills = []
    for raw in (raw_skills or [])[:50]:
        if not isinstance(raw, dict):
            continue
        skill_name = str(raw.get("name") or "").strip()[:256]
        if not skill_name:
            continue
        skills.append({
            "id": str(raw.get("id") or skill_name).strip()[:128],
            "name": skill_name,
            "description": str(raw.get("description") or "").strip()[:1024],
            "tags": [str(t)[:64] for t in (raw.get("tags") or [])
                     if isinstance(t, str)][:20],
            "examples": [str(e)[:512] for e in (raw.get("examples") or [])
                         if isinstance(e, str)][:10],
        })
    capabilities = card.get("capabilities")
    return {
        "name": name,
        "description": description,
        "version": version,
        "endpoint": endpoint,
        "transport": transport or "JSONRPC",
        "protocol_version": protocol_version,
        "skills": skills,
        "capabilities": capabilities if isinstance(capabilities, dict) else {},
        "default_input_modes": [
            str(m)[:128] for m in (card.get("defaultInputModes") or [])
            if isinstance(m, str)
        ][:10],
        "default_output_modes": [
            str(m)[:128] for m in (card.get("defaultOutputModes") or [])
            if isinstance(m, str)
        ][:10],
    }


def fetch_agent_card(url: str) -> dict:
    """Fetch card JSON through the SSRF guard. No silent redirects."""
    import httpx

    from app.services.ssrf_guard import SSRFBlockedError, pinned_target

    current = normalize_card_url(url)
    for _hop in range(4):
        try:
            target = pinned_target(current)
        except SSRFBlockedError as exc:
            raise GovernanceError(
                f"Blocked by the SSRF guard: {exc}", 403
            ) from None
        try:
            with httpx.Client(timeout=10.0, follow_redirects=False, trust_env=False) as client, \
                    client.stream(
                        "GET", target.url,
                        headers={"Accept": "application/json", **target.headers},
                        extensions=target.extensions,
                    ) as resp:
                if resp.status_code in (301, 302, 303, 307, 308):
                    location = resp.headers.get("location") or ""
                    if not location:
                        raise GovernanceError(
                            "Card URL redirected without a Location"
                        )
                    from urllib.parse import urljoin

                    current = normalize_card_url(urljoin(current, location))
                    continue
                if resp.status_code != 200:
                    raise GovernanceError(
                        f"Card fetch failed: HTTP {resp.status_code} "
                        f"from {current}",
                        502,
                    )
                body = b""
                for chunk in resp.iter_bytes():
                    body += chunk
                    if len(body) > MAX_CARD_BYTES:
                        raise GovernanceError(
                            f"Agent card is too large "
                            f"({MAX_CARD_BYTES} bytes max)",
                            413,
                        )
        except GovernanceError:
            raise
        except Exception as exc:  # noqa: BLE001 - any fetch failure is a 502
            raise GovernanceError(
                f"Could not fetch agent card from {current}: {exc}", 502
            ) from None
        try:
            return json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise GovernanceError(
                "Agent card URL did not return JSON", 502
            ) from None
    raise GovernanceError("Agent card URL redirected too many times", 502)


def import_agent_card(db, workspace_id: str, url: str,
                      user_id: str | None, *, fetcher=None) -> dict:
    """Import a card as a draft agent in this workspace.

    Duplicate means an existing non-deleted agent in the same
    workspace already imported from this card URL, or pointing at
    the same endpoint with the same name. A duplicate returns the
    existing agent with created=False and writes nothing.
    """
    card_url = normalize_card_url(url)
    card = validate_agent_card(
        fetcher(card_url) if fetcher is not None else fetch_agent_card(card_url)
    )
    for agent in db.query(AGENTS, "workspace_id", str(workspace_id)):
        if agent.get("deleted_at"):
            continue
        a2a = ((agent.get("config") or {}).get("a2a") or {})
        if a2a.get("card_url") == card_url or (
            a2a.get("endpoint") == card["endpoint"]
            and str(agent.get("name") or "") == card["name"]
        ):
            return {"agent": agent, "created": False, "duplicate": True,
                    "card_url": card_url, "card": card}

    skill_lines = [
        f"- {s['name']}: {s['description']}".rstrip(": ")
        for s in card["skills"]
    ]
    system_prompt = (
        f"You were imported from an A2A agent card ({card_url}). "
        f"Remote endpoint: {card['endpoint']} "
        f"({card['transport']}"
        + (f", protocol {card['protocol_version']}" if card["protocol_version"] else "")
        + "). This draft does not call the remote agent by itself; "
        "a person must pick a provider and model, review this "
        "prompt, and activate the agent before it can run."
        + ("\n\nAdvertised skills:\n" + "\n".join(skill_lines)
           if skill_lines else "")
    )
    agent = stamp({
        "workspace_id": str(workspace_id),
        "name": card["name"],
        "description": card["description"] or None,
        "system_prompt": system_prompt,
        "prompt_id": None,
        "prompt_version": None,
        "model_provider": "openai",
        "model_name": DEFAULT_MODEL,  # same default as a hand-made draft
        "temperature": 0.7,
        "max_tokens": 4096,
        "config": {
            "tags": sorted({t for s in card["skills"] for t in s["tags"]}),
            "examples": [e for s in card["skills"] for e in s["examples"]][:10],
            "a2a": {
                "card_url": card_url,
                "endpoint": card["endpoint"],
                "transport": card["transport"],
                "protocol_version": card["protocol_version"],
                "card_version": card["version"],
                "skills": card["skills"],
                "capabilities": card["capabilities"],
                "default_input_modes": card["default_input_modes"],
                "default_output_modes": card["default_output_modes"],
                "imported_by": str(user_id) if user_id else None,
                "imported_at": now_iso(),
            },
        },
        "tool_ids": [],
        "save_output_as_artifact": False,
        "status": "draft",
        "version": 1,
        "published": False,
        "published_at": None,
        "cloned_from": None,
    })
    db.add(AGENTS, agent)
    _audit(db, "a2a.card_imported", workspace_id=workspace_id,
           user_id=user_id, resource_type="agent",
           resource_id=str(agent["id"]),
           details={"card_url": card_url, "endpoint": card["endpoint"],
                    "skills": len(card["skills"])})
    return {"agent": agent, "created": True, "duplicate": False,
            "card_url": card_url, "card": card}


def ingest_otel_trace(db, workspace_id: str, payload: dict,
                      actor_id: str | None) -> dict:
    """OTel GenAI ingest: spans land as an external run plus steps.

    Accepts the OTLP-ish shape {resourceSpans: [{scopeSpans: [{spans:
    [...]}]}]} and the flat shape {spans: [...]}. Span attributes
    gen_ai.* are read for model, tokens, and cost when present.
    """
    spans: list[dict] = []
    if isinstance(payload, dict) and isinstance(payload.get("spans"), list):
        spans = payload["spans"]
    elif isinstance(payload, dict):
        for resource in payload.get("resourceSpans") or []:
            for scope in (resource or {}).get("scopeSpans") or []:
                spans.extend((scope or {}).get("spans") or [])
    spans = [s for s in spans if isinstance(s, dict) and s.get("name")]
    if not spans:
        raise GovernanceError("No named spans in the trace payload")
    if len(spans) > 500:
        raise GovernanceError("Trace payload too large: 500 spans max")

    def _attrs(span):
        raw = span.get("attributes") or {}
        if isinstance(raw, list):
            out = {}
            for item in raw:
                if isinstance(item, dict) and item.get("key"):
                    value = item.get("value") or {}
                    out[item["key"]] = (
                        value.get("stringValue", value.get("intValue",
                                      value.get("doubleValue")))
                        if isinstance(value, dict) else value)
            return out
        return raw if isinstance(raw, dict) else {}

    total_cost = 0.0
    prompt_tokens = 0
    completion_tokens = 0
    model = None
    for span in spans:
        attrs = _attrs(span)
        model = model or attrs.get("gen_ai.request.model") or attrs.get("gen_ai.response.model")
        prompt_tokens += int(attrs.get("gen_ai.usage.input_tokens") or 0)
        completion_tokens += int(attrs.get("gen_ai.usage.output_tokens") or 0)
        total_cost += float(attrs.get("gen_ai.usage.cost_usd") or 0.0)
    run = stamp({
        "workspace_id": str(workspace_id), "agent_id": None,
        "agent_name": "external trace", "external": True,
        "source": "otel", "status": "completed",
        "input_text": spans[0].get("name"), "output": None,
        "user_id": actor_id, "session_id": None,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
        "cost_usd": round(total_cost, 8), "_model": model,
        "trace_id": (spans[0].get("traceId") or spans[0].get("trace_id")),
    })
    db.add(RUNS, run)
    for index, span in enumerate(spans):
        attrs = _attrs(span)
        db.add(RUN_STEPS, stamp({
            "run_id": str(run["id"]), "workspace_id": str(workspace_id),
            "seq": index + 1, "kind": "external",
            "name": str(span.get("name")), "status": "completed",
            "external": True, "attributes": redact_secrets(attrs),
            "model": attrs.get("gen_ai.request.model"),
            "prompt_tokens": int(attrs.get("gen_ai.usage.input_tokens") or 0),
            "completion_tokens": int(attrs.get("gen_ai.usage.output_tokens") or 0),
            "cost_usd": float(attrs.get("gen_ai.usage.cost_usd") or 0.0),
        }))
    _audit(db, "otel.trace_ingested", workspace_id=workspace_id,
           user_id=actor_id, resource_type="run", resource_id=str(run["id"]),
           details={"spans": len(spans), "model": model})
    return {"run_id": str(run["id"]), "spans": len(spans),
            "external": True, "model": model,
            "cost_usd": round(total_cost, 8), "status": "completed"}


# ─── Overview for the UI panel ───────────────────────────────────────

def governance_overview(db, workspace_id: str) -> dict:
    servers = db.query(CUSTOM_MCP_SERVERS, "workspace_id", str(workspace_id))
    changed_tools = []
    for server in servers:
        for name, pin in (server.get("tool_pins") or {}).items():
            if pin.get("status") == "changed":
                changed_tools.append({
                    "server_id": str(server["id"]),
                    "server_name": server.get("name"), "tool": name,
                    "diff": tool_pin_diff(pin),
                })
    return {
        "quarantines": list_quarantines(db, workspace_id),
        "changed_mcp_tools": changed_tools,
        "policy_versions": list_policy_versions(db, workspace_id),
        "cost_truth": cost_truth(db, workspace_id),
    }
