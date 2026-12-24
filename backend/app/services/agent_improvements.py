"""Batch 6 agent improvements: tool diet, cost forecast, lessons, shadow.

Own code, patterns from research-batch6-2026-12-17. No AGPL or
enterprise-folder code copied. Everything here is workspace scoped:
callers pass the already-checked workspace and agent, and every row
this module writes carries both ids so a lesson or shadow run can
never leak across tenants.
"""

import difflib
import json
import math
import re
from collections import Counter

from app.core.collections import AGENTS, CORRECTION_LESSONS, RUNS
from app.core.db import AnyDB, now_iso, stamp

DISCOVER_TOOL_NAME = "discover_tools"
TOOL_DIET_MIN_TOOLS = 10
TOOL_DIET_MIN_SCHEMA_TOKENS = 10_000
HOT_TOOL_LIMIT = 5
LESSON_LIMIT = 5


# ─── BM25 (stdlib only) ────────────────────────────────────────────

def _tokens(text: str) -> list[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(text or ""))
    return re.findall(r"[a-z0-9]+", spaced.lower())


def bm25_rank(query: str, docs: list[str]) -> list[tuple[int, float]]:
    """Rank doc indexes for query. Zero-score docs are dropped."""
    q = _tokens(query)
    if not q or not docs:
        return []
    tokenized = [_tokens(d) for d in docs]
    avg_len = sum(len(d) for d in tokenized) / max(len(tokenized), 1) or 1
    df = Counter()
    for doc in tokenized:
        df.update(set(doc))
    n = len(docs)
    scored: list[tuple[int, float]] = []
    for idx, doc in enumerate(tokenized):
        if not doc:
            continue
        tf = Counter(doc)
        score = 0.0
        for term in q:
            if term not in tf:
                continue
            idf = math.log(1 + (n - df[term] + 0.5) / (df[term] + 0.5))
            denom = tf[term] + 1.5 * (0.25 + 0.75 * len(doc) / avg_len)
            score += idf * (tf[term] * 2.5) / denom
        if score > 0:
            scored.append((idx, round(score, 6)))
    return sorted(scored, key=lambda pair: (-pair[1], pair[0]))


# ─── Tool diet ─────────────────────────────────────────────────────

def schema_tokens(schemas: list[dict]) -> int:
    return max(1, len(json.dumps(schemas, default=str)) // 4) if schemas else 0


def _schema_name(schema: dict) -> str:
    return str((schema.get("function") or {}).get("name") or "")


def _schema_doc(schema: dict) -> str:
    fn = schema.get("function") or {}
    params = fn.get("parameters") or {}
    props = params.get("properties") or {}
    arg_text = " ".join(
        f"{name} {(spec or {}).get('description') or ''}"
        for name, spec in props.items()
    )
    # Name repeated: a query naming the action should outrank a
    # description that merely mentions it. Parameter names and
    # descriptions stay searchable, so "user_id" finds its tool.
    name = str(fn.get("name") or "").replace("-", " ").replace("_", " ")
    return f"{name} {name} {name} {fn.get('description') or ''} {arg_text}"


def discover_schema(catalog_names: list[str]) -> dict:
    return {
        "type": "function",
        "function": {
            "name": DISCOVER_TOOL_NAME,
            "description": (
                "Search the full tool catalog and load matching tool "
                "schemas. Call this before saying a capability is "
                "missing. Catalog: " + ", ".join(catalog_names)
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "What you need to do, in plain words",
                    }
                },
                "required": ["query"],
            },
        },
    }


def tool_diet_plan(agent: dict, schemas: list[dict]) -> dict:
    """Decide what the model sees first.

    Small tool sets stay untouched: an extra search round trip costs
    more than it saves. Above the threshold the model gets pinned or
    first hot tools plus discover_tools, and the rest stay searchable.
    Permission filtering already happened upstream: schemas here are
    only tools this agent may call, so search cannot leak others.
    """
    config = (agent.get("config") or {}).get("tool_diet") or {}
    mode = str(config.get("mode") or "auto").lower()
    total_tokens = schema_tokens(schemas)
    names = [_schema_name(s) for s in schemas]
    active = mode == "always" or (
        mode == "auto"
        and len(schemas) >= TOOL_DIET_MIN_TOOLS
        and total_tokens >= TOOL_DIET_MIN_SCHEMA_TOKENS
    )
    if not active or len(schemas) <= HOT_TOOL_LIMIT:
        return {
            "active": False,
            "mode": mode,
            "offered": list(schemas),
            "catalog": [],
            "schema_tokens_before": total_tokens,
            "schema_tokens_after": total_tokens,
            "saved_tokens": 0,
        }
    pinned = [str(p) for p in config.get("pinned") or []]
    hot: list[dict] = []
    for name in pinned:
        match = next((s for s in schemas if _schema_name(s) == name), None)
        if match is not None and match not in hot:
            hot.append(match)
    for schema in schemas:
        if len(hot) >= HOT_TOOL_LIMIT:
            break
        if schema not in hot:
            hot.append(schema)
    catalog = [s for s in schemas if s not in hot]
    offered = hot + [discover_schema(names)]
    after = schema_tokens(offered)
    return {
        "active": True,
        "mode": mode,
        "offered": offered,
        "catalog": catalog,
        "schema_tokens_before": total_tokens,
        "schema_tokens_after": after,
        "saved_tokens": max(0, total_tokens - after),
    }


def discover_tools(query: str, catalog: list[dict], limit: int = 5) -> list[dict]:
    ranked = bm25_rank(query, [_schema_doc(s) for s in catalog])
    return [catalog[idx] for idx, _score in ranked[:limit]]


# ─── Pre-run cost forecast ─────────────────────────────────────────

def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100 * len(ordered)))
    return float(ordered[min(rank, len(ordered)) - 1])


def cost_forecast(
    db: AnyDB,
    workspace_id: str,
    agent: dict,
    input_text: str = "",
    remaining_budget_usd: float | None = None,
) -> dict:
    """p50/p90 from completed live runs only.

    Shadow and failed runs never enter the base: they would poison
    the estimate. Fallback chain agent+model, model in workspace,
    workspace overall, then a labelled cold start from input size.
    Unknown price stays unknown, never invented.
    """
    rows = [
        r for r in db.query(RUNS, "workspace_id", str(workspace_id))
        if r.get("status") == "completed"
        and not r.get("shadow_of_run_id")
        and not r.get("deleted_at")
    ]
    model = str(agent.get("model_name") or "")
    agent_id = str(agent.get("id") or "")

    def run_model(r: dict) -> str:
        return str(r.get("_model") or r.get("model") or r.get("model_name") or "")

    tiers = [
        ("agent_model", [r for r in rows if str(r.get("agent_id")) == agent_id and run_model(r) == model]),
        ("workspace_model", [r for r in rows if run_model(r) == model]),
        ("workspace", rows),
    ]
    basis, sample = "cold_start", []
    for name, tier in tiers:
        if tier:
            basis, sample = name, tier[-50:]
            break
    if sample:
        costs = [float(r.get("cost_usd") or 0) for r in sample]
        tokens = [float(r.get("total_tokens") or 0) for r in sample]
        p50_cost, p90_cost = _percentile(costs, 50), _percentile(costs, 90)
        result = {
            "basis": basis,
            "sample_count": len(sample),
            "confidence": "low" if len(sample) < 5 else "medium" if len(sample) < 20 else "high",
            "p50_cost_usd": round(p50_cost, 6),
            "p90_cost_usd": round(p90_cost, 6),
            "p50_tokens": int(_percentile(tokens, 50)),
            "p90_tokens": int(_percentile(tokens, 90)),
            "price_known": any(c > 0 for c in costs),
        }
    else:
        from app.services.model_pricing import lookup_pricing

        input_tokens = max(1, len(input_text or "") // 4)
        price = lookup_pricing(model)
        if price:
            p50 = input_tokens / 1000 * price["input"] + 500 / 1000 * price["output"]
            p90 = input_tokens / 1000 * price["input"] + 2000 / 1000 * price["output"]
            result = {
                "basis": basis, "sample_count": 0, "confidence": "low",
                "p50_cost_usd": round(p50, 6), "p90_cost_usd": round(p90, 6),
                "p50_tokens": input_tokens + 500, "p90_tokens": input_tokens + 2000,
                "price_known": True,
            }
        else:
            result = {
                "basis": basis, "sample_count": 0, "confidence": "low",
                "p50_cost_usd": None, "p90_cost_usd": None,
                "p50_tokens": input_tokens + 500, "p90_tokens": input_tokens + 2000,
                "price_known": False,
            }
    result["model"] = model
    result["over_budget"] = bool(
        remaining_budget_usd is not None
        and result["p90_cost_usd"] is not None
        and result["p90_cost_usd"] > remaining_budget_usd
    )
    result["remaining_budget_usd"] = remaining_budget_usd
    return result


# ─── Correction learning ───────────────────────────────────────────

def capture_correction(
    db: AnyDB,
    workspace_id: str,
    agent_id: str,
    *,
    first_draft: str,
    final_version: str,
    reason: str = "",
    author_id: str | None = None,
    run_id: str | None = None,
    source: str = "manual_edit",
) -> dict | None:
    """Store an inactive lesson candidate. Nothing self-activates."""
    if not str(first_draft or "").strip() or first_draft == final_version:
        return None
    diff = "\n".join(
        difflib.unified_diff(
            str(first_draft).splitlines(),
            str(final_version).splitlines(),
            lineterm="",
        )
    )[:4000]
    # Distill without a model call in v1: the human reason is the
    # rule when given, else the final version states the correction.
    # A reviewer edits it before approval either way.
    rule = str(reason or "").strip() or (
        "When a similar case comes up, match this corrected version: "
        + str(final_version).strip()[:500]
    )
    row = stamp({
        "workspace_id": str(workspace_id),
        "agent_id": str(agent_id),
        "run_id": run_id,
        "source": source,
        "author_id": author_id,
        "first_draft": str(first_draft)[:4000],
        "final_version": str(final_version)[:4000],
        "diff": diff,
        "reason": str(reason or "")[:1000],
        "rule": rule[:1000],
        "status": "pending",
        "created_at": now_iso(),
        "updated_at": now_iso(),
    })
    row["id"] = db.add(CORRECTION_LESSONS, row)
    return row


def list_lessons(db: AnyDB, workspace_id: str, agent_id: str) -> list[dict]:
    rows = [
        r for r in db.query(CORRECTION_LESSONS, "workspace_id", str(workspace_id))
        if str(r.get("agent_id")) == str(agent_id)
    ]
    return sorted(rows, key=lambda r: str(r.get("created_at") or ""), reverse=True)


def decide_lesson(
    db: AnyDB, workspace_id: str, agent_id: str, lesson_id: str,
    decision: str, rule: str | None = None,
) -> dict | None:
    row = db.get(CORRECTION_LESSONS, str(lesson_id))
    if (
        row is None
        or str(row.get("workspace_id")) != str(workspace_id)
        or str(row.get("agent_id")) != str(agent_id)
    ):
        return None
    status = {"approve": "approved", "reject": "rejected", "revoke": "revoked"}.get(decision)
    if status is None:
        raise ValueError("decision must be approve, reject or revoke")
    row["status"] = status
    if rule:
        row["rule"] = str(rule)[:1000]
    row["updated_at"] = now_iso()
    db.set(CORRECTION_LESSONS, str(lesson_id), dict(row))
    return row


def lessons_context(db: AnyDB, workspace_id: str, agent_id: str, input_text: str) -> str:
    """Approved lessons only, top matches, current instruction wins."""
    approved = [r for r in list_lessons(db, workspace_id, agent_id) if r.get("status") == "approved"]
    if not approved:
        return ""
    ranked = bm25_rank(input_text, [str(r.get("rule") or "") for r in approved])
    picked = [approved[idx] for idx, _ in ranked[:LESSON_LIMIT]] or approved[:LESSON_LIMIT]
    lines = "\n".join(f"- {r.get('rule')}" for r in picked)
    return (
        "Lessons from past corrections (approved by a human). "
        "The current user instruction overrides a lesson on conflict.\n" + lines
    )


# ─── Shadow mode ───────────────────────────────────────────────────

def shadow_config(agent: dict) -> dict:
    return dict((agent.get("config") or {}).get("shadow") or {})


def set_shadow(db: AnyDB, agent: dict, payload: dict) -> dict:
    """Store shadow snapshot + sample rate + daily cap on the agent."""
    config = dict(agent.get("config") or {})
    shadow = dict(config.get("shadow") or {})
    if "enabled" in payload:
        shadow["enabled"] = bool(payload["enabled"])
    if payload.get("snapshot") is not None:
        snap = dict(payload["snapshot"] or {})
        shadow["snapshot"] = {
            k: snap[k]
            for k in ("system_prompt", "model_provider", "model_name", "temperature", "max_tokens")
            if snap.get(k) is not None
        }
    if payload.get("sample_rate") is not None:
        shadow["sample_rate"] = min(1.0, max(0.0, float(payload["sample_rate"])))
    if payload.get("daily_cap_usd") is not None:
        shadow["daily_cap_usd"] = max(0.0, float(payload["daily_cap_usd"]))
    shadow.setdefault("sample_rate", 1.0)
    shadow.setdefault("daily_cap_usd", 1.0)
    config["shadow"] = shadow
    agent["config"] = config
    agent["updated_at"] = now_iso()
    db.set(AGENTS, str(agent["id"]), dict(agent))
    return shadow


def shadow_agent(agent: dict) -> dict | None:
    shadow = shadow_config(agent)
    if not shadow.get("enabled") or not shadow.get("snapshot"):
        return None
    clone = dict(agent)
    clone.update(shadow["snapshot"])
    config = dict(clone.get("config") or {})
    config["shadow"] = {**shadow, "enabled": False}
    config["shadow_run"] = True
    clone["config"] = config
    return clone


def shadow_spend_today(db: AnyDB, workspace_id: str, agent_id: str) -> float:
    today = now_iso()[:10]
    return sum(
        float(r.get("cost_usd") or 0)
        for r in db.query(RUNS, "workspace_id", str(workspace_id))
        if str(r.get("agent_id")) == str(agent_id)
        and r.get("shadow_of_run_id")
        and str(r.get("created_at") or "").startswith(today)
    )


def compare_shadow(db: AnyDB, workspace_id: str, agent_id: str) -> list[dict]:
    rows = [
        r for r in db.query(RUNS, "workspace_id", str(workspace_id))
        if str(r.get("agent_id")) == str(agent_id)
    ]
    by_id = {str(r.get("id")): r for r in rows}
    out = []
    for shadow in rows:
        live_id = shadow.get("shadow_of_run_id")
        if not live_id:
            continue
        live = by_id.get(str(live_id)) or {}
        out.append({
            "live_run_id": str(live_id),
            "shadow_run_id": str(shadow.get("id")),
            "live_output": live.get("output"),
            "shadow_output": shadow.get("output"),
            "live_cost_usd": live.get("cost_usd"),
            "shadow_cost_usd": shadow.get("cost_usd"),
            "live_tokens": live.get("total_tokens"),
            "shadow_tokens": shadow.get("total_tokens"),
            "shadow_status": shadow.get("status"),
            "created_at": shadow.get("created_at"),
        })
    return sorted(out, key=lambda r: str(r.get("created_at") or ""), reverse=True)


def promote_shadow(db: AnyDB, agent: dict, rollback: bool = False) -> dict:
    """Swap production fields with the shadow snapshot, keep rollback."""
    config = dict(agent.get("config") or {})
    shadow = dict(config.get("shadow") or {})
    snapshot = dict(shadow.get("snapshot") or {})
    if not snapshot:
        raise ValueError("no shadow version to promote")
    current = {
        k: agent.get(k)
        for k in ("system_prompt", "model_provider", "model_name", "temperature", "max_tokens")
        if agent.get(k) is not None
    }
    agent.update(snapshot)
    shadow["snapshot"] = current
    shadow["enabled"] = False if not rollback else shadow.get("enabled", False)
    config["shadow"] = shadow
    agent["config"] = config
    agent["updated_at"] = now_iso()
    db.set(AGENTS, str(agent["id"]), dict(agent))
    return agent


# ─── Lethal trifecta checker ───────────────────────────────────────
# Willison's trifecta / Meta rule of two: one session should not
# combine private data, untrusted content and an exit or state
# change. The runtime taint gate already forces approval when a
# tainted run reaches an egress tool. This checker is the config
# side: it names which of the agent's tools light each leg, before
# a run, so the owner can remove a leg instead of trusting the gate.

_PRIVATE_HINTS = (
    "knowledge", "memory", "secret", "database", "postgres", "sql",
    "file", "document", "drive", "notion", "crm", "customer",
)
_UNTRUSTED_HINTS = (
    "web-search", "web-extract", "github-search", "browse", "fetch",
    "scrape", "rss", "inbox", "email-read", "webhook",
)


def _tool_label(tool: dict) -> str:
    return str(tool.get("slug") or tool.get("name") or tool.get("id") or "tool")


def trifecta_report(agent: dict, tools: list[dict]) -> dict:
    from app.services.guardrails import (
        guardrail_config,
        is_destructive_tool,
        is_egress_tool,
    )

    legs: dict[str, list[str]] = {
        "private_data": [],
        "untrusted_content": [],
        "egress_or_state_change": [],
    }
    for tool in tools or []:
        label = _tool_label(tool)
        slug = str(tool.get("slug") or "").lower()
        params = tool.get("parameters") or {}
        tool_type = str(tool.get("tool_type") or "").lower()
        connected = bool(
            params.get("connector_connection_id") or params.get("mcp_server_id")
        )
        if connected or tool_type in ("connector", "mcp") or any(
            hint in slug for hint in _PRIVATE_HINTS
        ):
            legs["private_data"].append(label)
        method = str(params.get("method") or "GET").upper()
        if (
            any(hint in slug for hint in _UNTRUSTED_HINTS)
            or connected
            or tool_type in ("connector", "mcp")
            or (bool(params.get("url") or params.get("endpoint")) and method == "GET")
        ):
            legs["untrusted_content"].append(label)
        if is_egress_tool(tool) or is_destructive_tool(tool):
            legs["egress_or_state_change"].append(label)
    for key in legs:
        legs[key] = sorted(set(legs[key]))
    lit = [key for key, names in legs.items() if names]
    cfg = guardrail_config(agent)
    mitigations = []
    if cfg.get("injection_policy") != "off":
        mitigations.append(
            "injection policy on: a run that consumed untrusted tool "
            "output needs approval before an egress or write tool"
        )
    if cfg.get("approval_mode") == "all":
        mitigations.append("approval mode all: every tool call needs a human")
    if len(lit) == 3:
        verdict = "trifecta"
        advice = (
            "All three legs are present in one agent. Remove one leg "
            "(drop the exit tool, split reading and sending across two "
            "agents, or keep private data out of this agent), or keep "
            "human approval on every exit."
        )
    elif len(lit) == 2:
        verdict = "watch"
        advice = (
            "Two legs present. Adding the third completes the "
            "trifecta, so check again before giving this agent a new "
            "tool type."
        )
    else:
        verdict = "ok"
        advice = "At most one leg present. No trifecta combination."
    return {
        "legs": {
            key: {"present": bool(names), "tools": names}
            for key, names in legs.items()
        },
        "legs_present": len(lit),
        "verdict": verdict,
        "advice": advice,
        "mitigations": mitigations,
    }


# ─── Self-review checklist from failures ───────────────────────────
# Enhancement #16: the agent builds a pre-flight checklist from its
# own failed runs. Deterministic categories, no model call. Items
# are on by default, the owner can disable one, and enabled items
# ride into the run as a system note next to correction lessons.

_CHECKLIST_RULES = (
    ("timeout", ("timeout", "timed out", "deadline"),
     "Watch the clock: split long work and stop before the run timeout."),
    ("rate_limit", ("rate limit", "429", "too many requests"),
     "Expect rate limits: batch calls and back off instead of retrying hot."),
    ("budget", ("budget", "cost cap", "spend limit"),
     "Stay inside the budget: prefer fewer, cheaper calls."),
    ("approval", ("approval", "rejected", "denied"),
     "Write actions may need approval: state the exact action plainly."),
    ("schema", ("schema", "validation", "invalid json", "parse"),
     "Match the output schema exactly and validate before finishing."),
    ("tool_error", ("tool", "connector", "mcp"),
     "Check tool arguments against the schema before calling."),
    ("provider", ("provider", "model", "gateway", "502", "503"),
     "Provider failures happen: finish with what you have if a call dies."),
)


def _checklist_config(agent: dict) -> dict:
    raw = ((agent.get("config") or {}).get("self_review") or {})
    return raw if isinstance(raw, dict) else {}


def self_review_checklist(db: AnyDB, workspace_id: str, agent: dict) -> dict:
    agent_id = str(agent.get("id") or "")
    failed = [
        r for r in db.query(RUNS, "workspace_id", str(workspace_id))
        if str(r.get("agent_id")) == agent_id
        and r.get("status") == "failed"
        and not r.get("deleted_at")
    ][-50:]
    counts: Counter = Counter()
    for run in failed:
        text = " ".join(
            str(run.get(k) or "")
            for k in ("error", "error_message", "output", "failure_reason")
        ).lower()
        matched = False
        for key, needles, _label in _CHECKLIST_RULES:
            if any(n in text for n in needles):
                counts[key] += 1
                matched = True
                break
        if not matched and text.strip():
            counts["other"] += 1
    disabled = set(str(k) for k in _checklist_config(agent).get("disabled") or [])
    items = []
    for key, _needles, label in _CHECKLIST_RULES:
        if counts.get(key):
            items.append({
                "key": key, "label": label, "failures": counts[key],
                "enabled": key not in disabled, "source": "failed_runs",
            })
    if counts.get("other"):
        items.append({
            "key": "other",
            "label": "Past runs failed for mixed reasons: verify the result before claiming success.",
            "failures": counts["other"],
            "enabled": "other" not in disabled, "source": "failed_runs",
        })
    for label in _checklist_config(agent).get("custom") or []:
        text = str(label).strip()[:300]
        if text:
            items.append({
                "key": "custom:" + text[:40], "label": text,
                "failures": 0, "enabled": True, "source": "custom",
            })
    items.sort(key=lambda i: (-i["failures"], i["key"]))
    return {"items": items, "failed_runs_scanned": len(failed)}


def set_self_review(db: AnyDB, agent: dict, payload: dict) -> dict:
    config = dict(agent.get("config") or {})
    current = dict(_checklist_config(agent))
    if payload.get("disabled") is not None:
        current["disabled"] = [str(k) for k in payload["disabled"]][:50]
    if payload.get("custom") is not None:
        current["custom"] = [
            str(c).strip()[:300] for c in payload["custom"] if str(c).strip()
        ][:20]
    config["self_review"] = current
    agent["config"] = config
    agent["updated_at"] = now_iso()
    db.set(AGENTS, str(agent["id"]), dict(agent))
    return current


def checklist_context(db: AnyDB, workspace_id: str, agent: dict) -> str:
    report = self_review_checklist(db, workspace_id, agent)
    enabled = [i for i in report["items"] if i["enabled"]]
    if not enabled:
        return ""
    lines = "\n".join(f"- [ ] {i['label']}" for i in enabled[:8])
    return (
        "Self-review checklist learned from this agent's past "
        "failures. Check each item before finishing. The current "
        "user instruction overrides a checklist item on conflict.\n"
        + lines
    )
