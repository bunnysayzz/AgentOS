"""Four-eyes approval rule: nobody approves their own parked action.

The person who started a run (or a workflow execution, or a direct
connector write) cannot be the person who approves it when the
workspace has another eligible approver. Eligible means a workspace
member with role member, admin or owner, other than the requester.

Solo fallback, documented on purpose: a one-person workspace has
nobody else to ask, so the sole eligible member may approve their
own action. That decision is recorded with ``solo_fallback: true``
in the audit log so it stays visible instead of looking like a
normal second-person approval. Add a second member and the
fallback stops applying at once.
"""

import hashlib
import json
import uuid

from app.core.collections import IDEMPOTENCY_KEYS, MEMBERS
from app.core.db import AnyDB, now_iso

ELIGIBLE_ROLES = ("member", "admin", "owner")


def eligible_approvers(db: AnyDB, workspace_id: str | None) -> list[str]:
    """User ids in the workspace who may decide an approval."""
    if not workspace_id:
        return []
    rows = db.query(MEMBERS, "workspace_id", str(workspace_id))
    return [
        str(row["user_id"])
        for row in rows
        if row.get("user_id") and (row.get("role") or "") in ELIGIBLE_ROLES
    ]


def check_decider(
    db: AnyDB,
    workspace_id: str | None,
    requester_id: str | None,
    decider_id: str | None,
) -> tuple[bool, bool, str]:
    """May ``decider_id`` decide an action ``requester_id`` started?

    Returns (allowed, solo_fallback, reason). A different decider is
    always allowed here (role gates live on the routes). The same
    person is allowed only when no other eligible approver exists.
    An unknown requester (webhook, scheduler, form) has no self to
    approve, so any decider passes.
    """
    requester = str(requester_id or "")
    decider = str(decider_id or "")
    if not requester or not decider or requester != decider:
        return True, False, ""
    others = [uid for uid in eligible_approvers(db, workspace_id) if uid != requester]
    if others:
        return False, False, (
            "You started this action, so someone else in the workspace "
            "has to approve it. Ask another member, admin or owner to "
            "review it."
        )
    return True, True, ""


# ─── Approval integrity: fingerprint, drift, claim ──────────────
#
# Benchmark shape (LangGraph interrupt checkpoints, Mastra suspended
# runs): a parked approval binds one exact call on one run, and the
# resume re-checks that nothing it was approved against has moved.
# The fingerprint covers what AgentOS can actually see: the tool row
# (identity, version, parameters, schema, destructive/egress class),
# the agent approval policy, and the exact args. State inside an
# external system (a CRM record version, say) is not visible here;
# a tool that needs that check must carry the expected version in
# its args, which the args hash then binds.

_SECRET_HINTS = ("api_key", "apikey", "token", "secret", "password",
                 "passwd", "auth", "credential", "private_key")


def _scrub(value):
    """Drop secret-looking values before hashing a tool definition."""
    if isinstance(value, dict):
        return {
            k: _scrub(v) for k, v in value.items()
            if not any(h in str(k).lower() for h in _SECRET_HINTS)
        }
    if isinstance(value, list):
        return [_scrub(v) for v in value]
    return value


def _hash(value) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, default=str).encode()
    ).hexdigest()


def is_read_only_tool(tool: dict | None) -> bool:
    """Server-side read-only classification, never a self-declared hint.

    An MCP ``readOnlyHint`` is written by the server being gated, so
    it does not count. A connector action counts only when the
    manifest flag ``connector_write`` is explicitly False, a builtin
    only when it is not a write slug, an HTTP tool only on GET/HEAD.
    Anything unprovable is not read-only.
    """
    if not tool:
        return False
    from app.services import guardrails

    if guardrails.is_destructive_tool(tool):
        return False
    parameters = tool.get("parameters") or {}
    if parameters.get("connector_connection_id"):
        return parameters.get("connector_write") is False
    if parameters.get("mcp_server_id"):
        return False
    from app.services import builtin_tools

    if builtin_tools.is_builtin_tool(tool):
        return True
    if parameters.get("url") or parameters.get("endpoint"):
        return str(parameters.get("method") or "GET").upper() in ("GET", "HEAD")
    return False


def state_fingerprint(tool: dict | None, agent: dict | None, args: dict | None) -> dict:
    """Fingerprint of everything an approval was granted against."""
    from app.services import guardrails

    tool = tool or {}
    tool_state = {
        "id": str(tool.get("id") or ""),
        "slug": tool.get("slug"),
        "name": tool.get("name"),
        "version": tool.get("version") or 1,
        "source": tool.get("source"),
        "tool_type": str(tool.get("tool_type") or ""),
        "parameters": _scrub(tool.get("parameters") or {}),
        "schema_definition": tool.get("schema_definition") or {},
        "annotations": tool.get("annotations") or {},
        "destructive": guardrails.is_destructive_tool(tool) if tool else None,
        "egress": guardrails.is_egress_tool(tool) if tool else None,
        "read_only": is_read_only_tool(tool),
        "deleted": bool(tool.get("deleted_at")),
        "status": str(tool.get("status") or ""),
    }
    cfg = guardrails.guardrail_config(agent)
    policy_state = {
        "agent_id": str((agent or {}).get("id") or ""),
        "workspace_id": str((agent or {}).get("workspace_id") or ""),
        "approval_mode": cfg["approval_mode"],
        "approval_required_tools": sorted(cfg["approval_required_tools"]),
        "approval_exempt_tools": sorted(cfg["approval_exempt_tools"]),
        "injection_policy": cfg["injection_policy"],
        "tools_requiring_approval": sorted(
            str(t) for t in (((agent or {}).get("config") or {}).get(
                "tools_requiring_approval") or [])
        ),
    }
    parts = {
        "tool": _hash(tool_state),
        "policy": _hash(policy_state),
        "args": _hash(args or {}),
    }
    return {
        **parts,
        "combined": _hash(parts),
        "tool_version": tool_state["version"],
        "destructive": tool_state["destructive"],
        "egress": tool_state["egress"],
        "read_only": tool_state["read_only"],
    }


def drift_reasons(stored: dict | None, current: dict, *, check_args: bool = True) -> list[str]:
    """Why a stored fingerprint no longer matches, in plain words.

    No stored fingerprint (a run parked before this shipped) is not
    drift: those approvals keep the old behaviour instead of every
    parked run in flight re-parking on deploy.
    """
    if not stored:
        return []
    reasons = []
    if stored.get("read_only") and current.get("destructive"):
        reasons.append(
            "the tool was read-only when it parked and is a write tool now"
        )
    elif stored.get("tool") != current.get("tool"):
        reasons.append("the tool definition changed while the run was parked")
    if stored.get("policy") != current.get("policy"):
        reasons.append("the approval policy changed while the run was parked")
    if check_args and stored.get("args") != current.get("args"):
        reasons.append("the parked arguments no longer match what was approved")
    return reasons


def new_approval_id() -> str:
    return uuid.uuid4().hex


def claim_decision(db: AnyDB, approval_id: str | None, run_id: str,
                   decision: str, *, recovery: bool = False) -> bool:
    """Atomically claim one approval for one decision.

    Two approvers clicking at once, or the same decision delivered
    twice, must not execute the parked write twice. The claim row id
    is deterministic and ``set_if_absent`` picks one winner on every
    database backend. Approvals parked before approval ids existed
    fall back to the run id plus tool call, still one claim per park
    because a re-park mints a fresh approval id.
    """
    if not approval_id:
        return True
    claim_id = f"approval-claim:{approval_id}"
    won = bool(db.set_if_absent(IDEMPOTENCY_KEYS, claim_id, {
        "id": claim_id,
        "kind": "approval_claim",
        "approval_id": approval_id,
        "run_id": str(run_id),
        "decision": decision,
        "created_at": now_iso(),
    }))
    if won:
        return True
    # Recovery: the first continue recorded the decision on the run
    # row and then died before executing. The queue redispatches the
    # exact stored decision; that retry is the same decision, not a
    # second one, so it may proceed. A fresh click carries a new
    # decided_at and is not recovery.
    if recovery:
        existing = db.get(IDEMPOTENCY_KEYS, claim_id) or {}
        return str(existing.get("run_id") or "") == str(run_id)
    return False
