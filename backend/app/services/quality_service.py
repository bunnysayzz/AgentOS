"""Batch 15 (#502): annotation queue, online eval sampling, alert rules.

One service for the three workspace quality loops that sit on top of
stored runs:

- Annotation queue: a completed run can be assigned to a reviewer,
  who records a thumbs up/down plus a note. The annotation lives on
  the run row, so the trace/inspector shows it with no second store.
- Online eval sampling: a workspace setting samples a percent of
  finished live runs for LLM judge scoring in the background, capped
  by a daily judge budget. Off by default. The guest demo workspace
  never spends: demo runs are refused before sampling.
- Alert rules: cost per day, error rate and failed run thresholds
  over a rolling window, delivered through the workspace Slack
  Notify tool config or a rule webhook URL. One incident (rule +
  UTC day) sends one alert; a failed delivery is not marked fired,
  so the next finished run retries it.

Settings live on the workspace row (``settings.quality``), the same
place budget settings live. Alert webhook URLs are stored but never
returned in full: reads mask them to scheme + host.
"""

import hashlib
import logging
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from app.core.collections import (
    AGENTS,
    EVAL_SUITES,
    PAIRWISE_PREFERENCES,
    PROMPT_EXPERIMENTS,
    PROMPTS,
    RUNS,
    TOOLS,
    WORKSPACES,
)
from app.core.db import AnyDB, new_id, now_iso

logger = logging.getLogger(__name__)

DEFAULT_ONLINE_EVAL = {
    "enabled": False,
    "sample_percent": 10,
    "daily_budget_usd": 1.0,
    "model_name": None,
    # Batch 16 (#539): thread level scoring shares the sampling
    # percent and daily budget above, with its own switch.
    "thread_enabled": False,
}

ALERT_METRICS = ("cost_per_day", "error_rate", "failed_runs")
ALERT_CHANNELS = ("slack", "webhook")


class QualityError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        self.message = message
        self.status_code = status_code
        super().__init__(self.message)


# ─── Settings ────────────────────────────────────────────────


def _workspace(db: AnyDB, workspace_id: str) -> dict:
    ws = db.get(WORKSPACES, str(workspace_id))
    if not ws:
        raise QualityError("Workspace not found", 404)
    return ws


def get_quality_settings(db: AnyDB, workspace_id: str) -> dict:
    """Stored quality settings over defaults. Never raises on a
    workspace that predates the feature."""
    ws = db.get(WORKSPACES, str(workspace_id))
    stored = ((ws or {}).get("settings") or {}).get("quality") or {}
    online = {**DEFAULT_ONLINE_EVAL, **(stored.get("online_eval") or {})}
    return {"online_eval": online, "alert_rules": list(stored.get("alert_rules") or [])}


def _save_quality_settings(db: AnyDB, workspace_id: str, quality: dict) -> dict:
    ws = _workspace(db, workspace_id)
    settings = dict(ws.get("settings") or {})
    settings["quality"] = quality
    ws["settings"] = settings
    db.set(WORKSPACES, str(workspace_id), ws)
    return quality


def update_online_eval_settings(db: AnyDB, workspace_id: str, patch: dict) -> dict:
    quality = get_quality_settings(db, workspace_id)
    online = dict(quality["online_eval"])
    for key in ("enabled", "sample_percent", "daily_budget_usd", "model_name", "thread_enabled"):
        if key in patch and patch[key] is not None:
            online[key] = patch[key]
    if "model_name" in patch and patch["model_name"] is None:
        online["model_name"] = None
    online["enabled"] = bool(online["enabled"])
    online["thread_enabled"] = bool(online.get("thread_enabled"))
    online["sample_percent"] = max(0, min(100, int(online["sample_percent"])))
    online["daily_budget_usd"] = max(0.0, float(online["daily_budget_usd"]))
    quality["online_eval"] = online
    _save_quality_settings(db, workspace_id, quality)
    return online


# ─── Annotation queue ────────────────────────────────────────


def _workspace_runs(db: AnyDB, workspace_id: str) -> list[dict]:
    rows = db.query(RUNS, "workspace_id", str(workspace_id))
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return rows


def annotation_queue(
    db: AnyDB, workspace_id: str, assignee_id: str | None = None,
    include_done: bool = False, limit: int = 100,
) -> dict:
    """Completed runs awaiting (or carrying) a human annotation.

    A run with no annotation record is unassigned, not pending:
    pending means assigned and not yet judged. The pending count is
    the queue badge number.
    """
    items = []
    pending = 0
    unassigned = 0
    for run in _workspace_runs(db, workspace_id):
        if run.get("status") != "completed":
            continue
        ann = run.get("annotation") or None
        if ann and ann.get("status") == "pending":
            pending += 1
        if not ann:
            unassigned += 1
        if assignee_id and str((ann or {}).get("assignee_id") or "") != str(assignee_id):
            continue
        if not include_done and ann and ann.get("status") == "done":
            continue
        if limit > 0 and len(items) < limit:
            items.append(_queue_item(run))
    return {
        "items": items,
        "pending_count": pending,
        "unassigned_count": unassigned,
    }


def _queue_item(run: dict) -> dict:
    return {
        "run_id": str(run["id"]),
        "agent_id": str(run.get("agent_id") or ""),
        "agent_name": run.get("agent_name"),
        "status": run.get("status"),
        "input": (run.get("input") or "")[:500],
        "output": (run.get("output") or "")[:1000],
        "created_at": run.get("created_at"),
        "annotation": run.get("annotation"),
        "online_eval": run.get("online_eval"),
        "prompt_label": run.get("prompt_label"),
        "prompt_version": run.get("prompt_version"),
    }


def _get_workspace_run(db: AnyDB, workspace_id: str, run_id: str) -> dict:
    run = db.get(RUNS, str(run_id))
    if run is None or str(run.get("workspace_id") or "") != str(workspace_id):
        raise QualityError("Run not found", 404)
    return run


def assign_annotation(
    db: AnyDB, workspace_id: str, run_id: str,
    assignee_id: str, assignee_name: str | None, assigned_by: str,
) -> dict:
    run = _get_workspace_run(db, workspace_id, run_id)
    if run.get("status") != "completed":
        raise QualityError("Only a completed run can be assigned for annotation")
    previous = run.get("annotation") or {}
    run["annotation"] = {
        "status": "pending",
        "assignee_id": str(assignee_id),
        "assignee_name": assignee_name,
        "verdict": None,
        "note": None,
        "assigned_by": str(assigned_by),
        "assigned_at": now_iso(),
        "annotated_by": None,
        "annotated_at": None,
        "previous_verdict": previous.get("verdict"),
    }
    db.set(RUNS, str(run["id"]), run)
    return _queue_item(run)


def annotate_run(
    db: AnyDB, workspace_id: str, run_id: str,
    verdict: str, note: str | None, annotated_by: str,
    annotated_by_name: str | None = None,
) -> dict:
    if verdict not in ("up", "down"):
        raise QualityError("Verdict must be up or down")
    run = _get_workspace_run(db, workspace_id, run_id)
    if run.get("status") != "completed":
        raise QualityError("Only a completed run can be annotated")
    ann = dict(run.get("annotation") or {})
    ann.update({
        "status": "done",
        "verdict": verdict,
        "note": (note or "").strip() or None,
        "annotated_by": str(annotated_by),
        "annotated_by_name": annotated_by_name,
        "annotated_at": now_iso(),
    })
    ann.setdefault("assignee_id", str(annotated_by))
    ann.setdefault("assignee_name", annotated_by_name)
    run["annotation"] = ann
    db.set(RUNS, str(run["id"]), run)
    return _queue_item(run)


# ─── Secret stripping for trace to dataset ───────────────────

_SECRET_TEXT_PATTERNS = [
    # Provider style keys and bearer tokens.
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"), "[redacted]"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{8,}", re.I), "Bearer [redacted]"),
    # key=value / key: value credential pairs.
    (re.compile(
        r"(?i)\b(api[_-]?key|access[_-]?token|auth[_-]?token|token|password|passwd|"
        r"secret|client[_-]?secret|private[_-]?key)\b(\s*[:=]\s*)\S+"
    ), r"\1\2[redacted]"),
    # Slack and generic webhook URLs carry the credential in the path.
    (re.compile(r"https://hooks\.slack\.com/\S+"), "[redacted webhook]"),
    (re.compile(r"(?i)\b(webhook[_-]?url)\b(\s*[:=]\s*)\S+"), r"\1\2[redacted]"),
    # AgentOS secret references never land in a dataset case.
    (re.compile(r"\{\{\s*secrets\.[A-Za-z0-9_\-]+\s*\}\}"), "[secret reference removed]"),
]


def strip_secrets_from_text(text: str | None) -> str:
    out = text or ""
    for pattern, replacement in _SECRET_TEXT_PATTERNS:
        out = pattern.sub(replacement, out)
    return out


def dataset_preview(db: AnyDB, workspace_id: str, run_id: str) -> dict:
    """Editable prefill for trace to dataset, secrets already stripped."""
    run = _get_workspace_run(db, workspace_id, run_id)
    return {
        "run_id": str(run["id"]),
        "status": run.get("status"),
        "input": strip_secrets_from_text(run.get("input") or ""),
        "expected_output": strip_secrets_from_text(run.get("output") or ""),
    }


# ─── Online eval sampling ────────────────────────────────────


def is_sampled(run_id: str, sample_percent: int) -> bool:
    """Deterministic sampling: the same run always lands the same way,
    so a retry never double-scores and tests are stable."""
    if sample_percent <= 0:
        return False
    if sample_percent >= 100:
        return True
    bucket = int(hashlib.sha256(str(run_id).encode()).hexdigest()[:8], 16) % 100
    return bucket < sample_percent


def _today_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def online_eval_spend_today(db: AnyDB, workspace_id: str) -> float:
    today = _today_utc()
    total = 0.0
    for run in _workspace_runs(db, workspace_id):
        for key in ("online_eval", "thread_eval"):
            scored = run.get(key) or {}
            if str(scored.get("scored_at") or "").startswith(today):
                total += float(scored.get("cost_usd") or 0.0)
    return round(total, 6)


async def maybe_score_online_eval(db: AnyDB, workspace_id: str, run: dict) -> dict | None:
    """Score one finished run when sampling picks it. Best effort:
    returns the stored score block, or None when skipped/refused.

    Refusals, in order: feature off, demo workspace (guest demo
    never spends), non-completed run, eval/judge runs, not sampled,
    daily judge budget already spent.
    """
    settings = get_quality_settings(db, workspace_id)["online_eval"]
    if not settings.get("enabled"):
        return None
    ws = db.get(WORKSPACES, str(workspace_id))
    if ws is not None and ws.get("is_demo"):
        return None
    if run.get("status") != "completed" or not (run.get("output") or "").strip():
        return None
    if run.get("eval_run_id") or run.get("online_eval"):
        return None
    if not is_sampled(str(run.get("id") or ""), int(settings["sample_percent"])):
        return None
    cap = float(settings["daily_budget_usd"])
    if cap <= 0 or online_eval_spend_today(db, workspace_id) >= cap:
        logger.info("online eval skipped for workspace %s: daily judge budget spent", workspace_id)
        return None

    from app.core import deployment
    from app.services import eval_service

    model = settings.get("model_name") or deployment.resolve_default_model(db)
    tc = {
        "input": strip_secrets_from_text(run.get("input") or "")[:4000],
        "expected_output": "",
        "criteria": "The response answers the input helpfully and correctly.",
    }
    verdict = await eval_service._llm_judge(
        db, str(workspace_id), model, tc, str(run.get("output") or "")[:8000],
    )
    if not verdict:
        return None
    cost = 0.0
    judge_run_id = verdict.get("judge_run_id")
    if judge_run_id:
        judge_run = db.get(RUNS, str(judge_run_id))
        if judge_run is not None:
            cost = float(judge_run.get("cost_usd") or 0.0)
    block = {
        "score": verdict.get("score"),
        "passed": bool(verdict.get("passed")),
        "reasoning": verdict.get("judge_reasoning") or "",
        "model": model,
        "judge_run_id": str(judge_run_id) if judge_run_id else None,
        "cost_usd": round(cost, 6),
        "scored_at": now_iso(),
    }
    fresh = db.get(RUNS, str(run["id"])) or run
    fresh["online_eval"] = block
    db.set(RUNS, str(fresh["id"]), fresh)
    return block


def online_eval_summary(db: AnyDB, workspace_id: str, days: int = 7) -> dict:
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    scored = []
    for run in _workspace_runs(db, workspace_id):
        block = run.get("online_eval") or {}
        if block.get("score") is not None and str(block.get("scored_at") or "") >= since:
            scored.append((run, block))
    scores = [float(b["score"]) for _r, b in scored]
    return {
        "scored_count": len(scored),
        "average_score": round(sum(scores) / len(scores), 3) if scores else None,
        "pass_rate": (
            round(sum(1 for _r, b in scored if b.get("passed")) / len(scored), 3)
            if scored else None
        ),
        "spend_today_usd": online_eval_spend_today(db, workspace_id),
        "recent": [
            {
                "run_id": str(run["id"]),
                "agent_name": run.get("agent_name"),
                "score": block.get("score"),
                "passed": bool(block.get("passed")),
                "reasoning": block.get("reasoning") or "",
                "scored_at": block.get("scored_at"),
            }
            for run, block in scored[:20]
        ],
    }


# ─── Alert rules ─────────────────────────────────────────────


def mask_webhook_url(url: str | None) -> str | None:
    if not url:
        return None
    parts = urlsplit(url)
    if parts.scheme and parts.netloc:
        return f"{parts.scheme}://{parts.netloc}/..."
    return "configured"


def public_alert_rule(rule: dict) -> dict:
    out = {k: v for k, v in rule.items() if k != "webhook_url"}
    out["has_webhook"] = bool(rule.get("webhook_url"))
    out["webhook_hint"] = mask_webhook_url(rule.get("webhook_url"))
    return out


def create_alert_rule(db: AnyDB, workspace_id: str, payload: dict) -> dict:
    metric = payload.get("metric")
    channel = payload.get("channel") or "slack"
    if metric not in ALERT_METRICS:
        raise QualityError(f"Metric must be one of {', '.join(ALERT_METRICS)}")
    if channel not in ALERT_CHANNELS:
        raise QualityError("Channel must be slack or webhook")
    if channel == "webhook" and not (payload.get("webhook_url") or "").strip():
        raise QualityError("A webhook channel rule needs a webhook URL")
    threshold = float(payload.get("threshold") or 0)
    if threshold <= 0:
        raise QualityError("Threshold must be above zero")
    if metric == "error_rate" and threshold > 100:
        raise QualityError("Error rate threshold is a percent, 0 to 100")
    rule = {
        "id": new_id(),
        "name": (payload.get("name") or "").strip() or f"{metric} alert",
        "metric": metric,
        "threshold": threshold,
        "window_hours": max(1, min(24 * 30, int(payload.get("window_hours") or 24))),
        "channel": channel,
        "webhook_url": (payload.get("webhook_url") or "").strip() or None,
        "enabled": payload.get("enabled", True) is not False,
        "last_fired_key": None,
        "last_fired_at": None,
        "last_error": None,
        "created_at": now_iso(),
    }
    quality = get_quality_settings(db, workspace_id)
    quality["alert_rules"] = [*quality["alert_rules"], rule]
    _save_quality_settings(db, workspace_id, quality)
    return public_alert_rule(rule)


def delete_alert_rule(db: AnyDB, workspace_id: str, rule_id: str) -> bool:
    quality = get_quality_settings(db, workspace_id)
    kept = [r for r in quality["alert_rules"] if str(r.get("id")) != str(rule_id)]
    if len(kept) == len(quality["alert_rules"]):
        return False
    quality["alert_rules"] = kept
    _save_quality_settings(db, workspace_id, quality)
    return True


def set_alert_rule_enabled(db: AnyDB, workspace_id: str, rule_id: str, enabled: bool) -> dict:
    quality = get_quality_settings(db, workspace_id)
    for rule in quality["alert_rules"]:
        if str(rule.get("id")) == str(rule_id):
            rule["enabled"] = bool(enabled)
            _save_quality_settings(db, workspace_id, quality)
            return public_alert_rule(rule)
    raise QualityError("Alert rule not found", 404)


def metric_value(db: AnyDB, workspace_id: str, rule: dict) -> float:
    """Current metric value over the rule window (cost is UTC today)."""
    metric = rule.get("metric")
    if metric == "cost_per_day":
        today = _today_utc()
        return round(sum(
            float(r.get("cost_usd") or 0.0) + float(r.get("child_cost_usd") or 0.0)
            for r in _workspace_runs(db, workspace_id)
            if str(r.get("created_at") or "").startswith(today)
        ), 6)
    since = (
        datetime.now(timezone.utc) - timedelta(hours=int(rule.get("window_hours") or 24))
    ).isoformat()
    finished = [
        r for r in _workspace_runs(db, workspace_id)
        if str(r.get("created_at") or "") >= since
        and r.get("status") in ("completed", "failed")
    ]
    failed = [r for r in finished if r.get("status") == "failed"]
    if metric == "failed_runs":
        return float(len(failed))
    if metric == "error_rate":
        if not finished:
            return 0.0
        return round(100.0 * len(failed) / len(finished), 2)
    return 0.0


def _slack_tool_url(db: AnyDB, workspace_id: str) -> str:
    for tool in db.query(TOOLS, "workspace_id", str(workspace_id)):
        slug = str(tool.get("slug") or "")
        if slug == "slack-notify" or slug.startswith("slack-notify-"):
            url = str(((tool.get("parameters") or {}).get("webhook_url") or "")).strip()
            if url:
                return url
    return ""


async def deliver_alert(
    db: AnyDB, workspace_id: str, rule: dict, message: str,
) -> dict:
    """Send one alert through the rule channel. Raises QualityError
    with a readable reason when the channel is not configured or the
    delivery fails, so callers never mark an undelivered alert fired."""
    channel = rule.get("channel") or "slack"
    if channel == "slack":
        url = _slack_tool_url(db, workspace_id)
        if not url:
            raise QualityError(
                "Slack Notify has no webhook URL configured in this workspace. "
                "Set webhook_url on the Slack Notify tool, or use a webhook rule."
            )
        payload = {"text": message}
    else:
        url = str(rule.get("webhook_url") or "").strip()
        if not url:
            raise QualityError("This alert rule has no webhook URL configured")
        payload = {"text": message, "rule": rule.get("name"), "metric": rule.get("metric")}

    import httpx

    from app.services.ssrf_guard import SSRFBlockedError, pinned_target

    try:
        target = pinned_target(url)
    except SSRFBlockedError as exc:
        raise QualityError(f"Blocked by the SSRF guard: {exc}") from exc
    try:
        async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
            resp = await client.post(
                target.url, json=payload,
                headers=target.headers or None,
                extensions=target.extensions or None,
            )
    except Exception as exc:  # noqa: BLE001 - surfaced as a delivery error
        raise QualityError(f"Alert delivery failed: {type(exc).__name__}") from exc
    if resp.status_code >= 400:
        raise QualityError(f"Alert webhook answered {resp.status_code}")
    return {"delivered": True, "channel": channel, "status_code": resp.status_code}


def _alert_message(rule: dict, value: float) -> str:
    labels = {
        "cost_per_day": ("Cost today", f"${value:.2f}", f"${float(rule['threshold']):.2f}"),
        "error_rate": ("Error rate", f"{value:.1f}%", f"{float(rule['threshold']):.1f}%"),
        "failed_runs": ("Failed runs", f"{int(value)}", f"{int(float(rule['threshold']))}"),
    }
    label, shown, limit = labels.get(rule.get("metric"), (str(rule.get("metric")), str(value), str(rule.get("threshold"))))
    return (
        f"AgentOS alert: {rule.get('name')}. {label} is {shown}, "
        f"at or above the {limit} threshold "
        f"(window {rule.get('window_hours') or 24}h)."
    )


async def evaluate_alert_rules(db: AnyDB, workspace_id: str) -> list[dict]:
    """Check every enabled rule once. One incident per rule per UTC
    day: a crossed rule that already fired today stays quiet."""
    quality = get_quality_settings(db, workspace_id)
    results = []
    changed = False
    for rule in quality["alert_rules"]:
        if not rule.get("enabled"):
            continue
        value = metric_value(db, workspace_id, rule)
        crossed = value >= float(rule.get("threshold") or 0)
        incident_key = f"{rule.get('id')}:{_today_utc()}"
        entry = {
            "rule_id": str(rule.get("id")),
            "name": rule.get("name"),
            "metric": rule.get("metric"),
            "value": value,
            "threshold": rule.get("threshold"),
            "crossed": crossed,
            "fired": False,
            "deduped": False,
            "error": None,
        }
        if crossed and rule.get("last_fired_key") == incident_key:
            entry["deduped"] = True
        elif crossed:
            try:
                await deliver_alert(db, workspace_id, rule, _alert_message(rule, value))
                rule["last_fired_key"] = incident_key
                rule["last_fired_at"] = now_iso()
                rule["last_error"] = None
                entry["fired"] = True
                changed = True
            except QualityError as exc:
                rule["last_error"] = exc.message
                entry["error"] = exc.message
                changed = True
        results.append(entry)
    if changed:
        _save_quality_settings(db, workspace_id, quality)
    return results


async def send_test_alert(db: AnyDB, workspace_id: str, rule_id: str) -> dict:
    quality = get_quality_settings(db, workspace_id)
    rule = next(
        (r for r in quality["alert_rules"] if str(r.get("id")) == str(rule_id)), None
    )
    if rule is None:
        raise QualityError("Alert rule not found", 404)
    value = metric_value(db, workspace_id, rule)
    message = (
        f"AgentOS test alert for rule {rule.get('name')}. "
        f"Current {rule.get('metric')} value is {value}, "
        f"threshold {rule.get('threshold')}."
    )
    result = await deliver_alert(db, workspace_id, rule, message)
    return {**result, "rule_id": str(rule_id), "value": value}


def quality_summary(db: AnyDB, workspace_id: str) -> dict:
    """Dashboard block: queue depth, online eval score, alert state."""
    queue = annotation_queue(db, workspace_id, limit=0)
    settings = get_quality_settings(db, workspace_id)
    rules = settings["alert_rules"]
    return {
        "pending_annotations": queue["pending_count"],
        "unassigned_runs": queue["unassigned_count"],
        "online_eval": {
            "enabled": bool(settings["online_eval"].get("enabled")),
            **online_eval_summary(db, workspace_id),
        },
        "alert_rules": {
            "total": len(rules),
            "enabled": sum(1 for r in rules if r.get("enabled")),
            "last_fired_at": max(
                (r.get("last_fired_at") or "" for r in rules), default=""
            ) or None,
        },
    }


# ─── Batch 16 (#539): pairwise, thread eval, analytics, experiments ──


def _pair_key(left_id: str, right_id: str) -> tuple[str, str]:
    return tuple(sorted((str(left_id), str(right_id))))  # type: ignore[return-value]


def list_pairwise_preferences(db: AnyDB, workspace_id: str, limit: int = 50) -> list[dict]:
    rows = db.query(PAIRWISE_PREFERENCES, "workspace_id", str(workspace_id))
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return rows[:limit]


def pairwise_queue(db: AnyDB, workspace_id: str, limit: int = 20) -> dict:
    """Side by side pairs of completed runs from the same agent.

    Consecutive completed runs per agent form a pair, newest first.
    A pair that already has a stored preference leaves the queue, so
    the reviewer always sees fresh comparisons.
    """
    compared = {
        _pair_key(r.get("left_run_id"), r.get("right_run_id"))
        for r in db.query(PAIRWISE_PREFERENCES, "workspace_id", str(workspace_id))
    }
    by_agent: dict[str, list[dict]] = {}
    for run in _workspace_runs(db, workspace_id):
        if run.get("status") != "completed":
            continue
        agent_key = str(run.get("agent_id") or run.get("agent_name") or "")
        if not agent_key:
            continue
        by_agent.setdefault(agent_key, []).append(run)
    pairs = []
    for agent_key, runs in by_agent.items():
        for index in range(0, len(runs) - 1, 2):
            left, right = runs[index], runs[index + 1]
            if _pair_key(left["id"], right["id"]) in compared:
                continue
            pairs.append({
                "agent_id": str(left.get("agent_id") or ""),
                "agent_name": left.get("agent_name") or right.get("agent_name"),
                "left": _queue_item(left),
                "right": _queue_item(right),
            })
    pairs.sort(
        key=lambda pair: pair["left"].get("created_at") or "", reverse=True
    )
    return {
        "pairs": pairs[:limit],
        "preferences": list_pairwise_preferences(db, workspace_id),
    }


def record_pairwise_preference(
    db: AnyDB, workspace_id: str,
    left_run_id: str, right_run_id: str,
    winner: str, note: str | None,
    reviewed_by: str, reviewed_by_name: str | None = None,
) -> dict:
    """Store which of two same-agent runs was better, or a tie."""
    if winner not in ("left", "right", "tie"):
        raise QualityError("Winner must be left, right or tie")
    if str(left_run_id) == str(right_run_id):
        raise QualityError("Pick two different runs to compare")
    left = _get_workspace_run(db, workspace_id, left_run_id)
    right = _get_workspace_run(db, workspace_id, right_run_id)
    for run in (left, right):
        if run.get("status") != "completed":
            raise QualityError("Only completed runs can be compared")
    left_agent = str(left.get("agent_id") or left.get("agent_name") or "")
    right_agent = str(right.get("agent_id") or right.get("agent_name") or "")
    if not left_agent or left_agent != right_agent:
        raise QualityError("Pairwise review compares two runs of the same agent")
    winner_run_id = (
        str(left["id"]) if winner == "left"
        else str(right["id"]) if winner == "right"
        else None
    )
    row = {
        "id": new_id(),
        "workspace_id": str(workspace_id),
        "agent_id": str(left.get("agent_id") or ""),
        "agent_name": left.get("agent_name") or right.get("agent_name"),
        "left_run_id": str(left["id"]),
        "right_run_id": str(right["id"]),
        "winner": winner,
        "winner_run_id": winner_run_id,
        "note": (note or "").strip() or None,
        "reviewed_by": str(reviewed_by),
        "reviewed_by_name": reviewed_by_name,
        "created_at": now_iso(),
    }
    db.add(PAIRWISE_PREFERENCES, row)
    return row


def _session_runs(db: AnyDB, workspace_id: str, session_id: str) -> list[dict]:
    rows = [
        r for r in _workspace_runs(db, workspace_id)
        if str(r.get("session_id") or "") == str(session_id)
        and r.get("status") == "completed"
        and not r.get("eval_run_id")
    ]
    rows.sort(key=lambda r: r.get("created_at") or "")
    return rows


async def maybe_score_thread_eval(
    db: AnyDB, workspace_id: str, run: dict
) -> dict | None:
    """Score a whole chat session, sampled like online evals.

    There is no separate server session entity for chat: a thread
    is the completed runs that share one session_id in this
    workspace, which is exactly how runs already record a chat.
    The block lands on the latest run of the session and records
    the run count it scored, so a longer session can score again
    while the same session state never double-spends. Sampling
    hashes the session id and the spend counts against the same
    daily judge budget as single-run online evals.
    """
    settings = get_quality_settings(db, workspace_id)["online_eval"]
    if not settings.get("enabled") or not settings.get("thread_enabled"):
        return None
    ws = db.get(WORKSPACES, str(workspace_id))
    if ws is not None and ws.get("is_demo"):
        return None
    session_id = str(run.get("session_id") or "")
    if not session_id or run.get("status") != "completed":
        return None
    if run.get("eval_run_id"):
        return None
    thread = _session_runs(db, workspace_id, session_id)
    if len(thread) < 2:
        return None
    latest = thread[-1]
    existing = latest.get("thread_eval") or {}
    if existing.get("run_count") == len(thread):
        return None
    if not is_sampled(session_id, int(settings["sample_percent"])):
        return None
    cap = float(settings["daily_budget_usd"])
    if cap <= 0 or online_eval_spend_today(db, workspace_id) >= cap:
        logger.info(
            "thread eval skipped for workspace %s: daily judge budget spent",
            workspace_id,
        )
        return None

    from app.core import deployment
    from app.services import eval_service

    model = settings.get("model_name") or deployment.resolve_default_model(db)
    turns = []
    for entry in thread[-20:]:
        turns.append(
            "User: "
            + strip_secrets_from_text(entry.get("input") or "")[:1000]
            + "\nAssistant: "
            + strip_secrets_from_text(entry.get("output") or "")[:2000]
        )
    transcript = "\n\n".join(turns)[:12000]
    tc = {
        "input": f"A chat session with {len(thread)} completed turns.",
        "expected_output": "",
        "criteria": (
            "Score the whole session: answers stay correct and "
            "consistent across turns, follow-ups use earlier context, "
            "and the session reaches the user goal without dead ends."
        ),
    }
    verdict = await eval_service._llm_judge(
        db, str(workspace_id), model, tc, transcript,
    )
    if not verdict:
        return None
    cost = 0.0
    judge_run_id = verdict.get("judge_run_id")
    if judge_run_id:
        judge_run = db.get(RUNS, str(judge_run_id))
        if judge_run is not None:
            cost = float(judge_run.get("cost_usd") or 0.0)
    block = {
        "score": verdict.get("score"),
        "passed": bool(verdict.get("passed")),
        "reasoning": verdict.get("judge_reasoning") or "",
        "model": model,
        "judge_run_id": str(judge_run_id) if judge_run_id else None,
        "cost_usd": round(cost, 6),
        "scored_at": now_iso(),
        "session_id": session_id,
        "run_count": len(thread),
        "run_ids": [str(r["id"]) for r in thread],
        "agent_id": str(latest.get("agent_id") or ""),
        "agent_name": latest.get("agent_name"),
    }
    fresh = db.get(RUNS, str(latest["id"])) or latest
    fresh["thread_eval"] = block
    db.set(RUNS, str(fresh["id"]), fresh)
    return block


async def score_finished_run(db: AnyDB, workspace_id: str, run: dict) -> None:
    """Online then thread scoring, sequential so both read one budget."""
    await maybe_score_online_eval(db, workspace_id, run)
    fresh = db.get(RUNS, str(run.get("id") or "")) or run
    await maybe_score_thread_eval(db, workspace_id, fresh)


def thread_eval_list(db: AnyDB, workspace_id: str, limit: int = 20) -> dict:
    """Latest scored thread per session, newest first."""
    by_session: dict[str, dict] = {}
    for run in _workspace_runs(db, workspace_id):
        block = run.get("thread_eval") or {}
        session_id = str(block.get("session_id") or "")
        if not session_id or block.get("score") is None:
            continue
        current = by_session.get(session_id)
        if current is None or str(block.get("scored_at") or "") > str(
            current.get("scored_at") or ""
        ):
            by_session[session_id] = block
    items = sorted(
        by_session.values(),
        key=lambda b: b.get("scored_at") or "",
        reverse=True,
    )[:limit]
    scores = [float(b["score"]) for b in items]
    return {
        "items": items,
        "scored_count": len(items),
        "average_score": round(sum(scores) / len(scores), 3) if scores else None,
        "spend_today_usd": online_eval_spend_today(db, workspace_id),
    }


def score_analytics(db: AnyDB, workspace_id: str, days: int = 30) -> dict:
    """Annotation and judge trends per agent over time.

    Daily buckets inside the window plus per-agent totals. Days
    with no signal are omitted from a series, never faked as zero
    scores: an average over no scores is None, not 0.
    """
    days = max(1, min(365, int(days or 30)))
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
    agents: dict[str, dict] = {}

    def bucket(agent_id: str, agent_name, day: str) -> dict:
        agent = agents.setdefault(agent_id, {
            "agent_id": agent_id,
            "agent_name": agent_name,
            "annotations_up": 0,
            "annotations_down": 0,
            "judge_scores": [],
            "thread_scores": [],
            "pairwise_wins": 0,
            "pairwise_losses": 0,
            "pairwise_ties": 0,
            "days": {},
        })
        if agent_name and not agent.get("agent_name"):
            agent["agent_name"] = agent_name
        return agent["days"].setdefault(day, {
            "date": day,
            "annotations_up": 0,
            "annotations_down": 0,
            "judge_scores": [],
            "thread_scores": [],
        })

    for run in _workspace_runs(db, workspace_id):
        agent_id = str(run.get("agent_id") or run.get("agent_name") or "unknown")
        ann = run.get("annotation") or {}
        if ann.get("status") == "done" and ann.get("verdict") in ("up", "down"):
            day = str(ann.get("annotated_at") or run.get("created_at") or "")[:10]
            if day >= since:
                row = bucket(agent_id, run.get("agent_name"), day)
                key = "annotations_up" if ann["verdict"] == "up" else "annotations_down"
                row[key] += 1
                agents[agent_id][key] += 1
        for field, series in (("online_eval", "judge_scores"),
                              ("thread_eval", "thread_scores")):
            block = run.get(field) or {}
            if block.get("score") is None:
                continue
            day = str(block.get("scored_at") or "")[:10]
            if day < since:
                continue
            row = bucket(agent_id, run.get("agent_name"), day)
            row[series].append(float(block["score"]))
            agents[agent_id][series].append(float(block["score"]))

    run_agent = {
        str(r["id"]): str(r.get("agent_id") or r.get("agent_name") or "unknown")
        for r in _workspace_runs(db, workspace_id)
    }
    for pref in db.query(PAIRWISE_PREFERENCES, "workspace_id", str(workspace_id)):
        day = str(pref.get("created_at") or "")[:10]
        if day < since:
            continue
        agent_id = str(pref.get("agent_id") or "unknown")
        bucket(agent_id, pref.get("agent_name"), day)
        if pref.get("winner") == "tie":
            agents[agent_id]["pairwise_ties"] += 1
        elif pref.get("winner_run_id"):
            agents[agent_id]["pairwise_wins"] += 1
            loser_id = (
                pref.get("right_run_id")
                if pref.get("winner") == "left"
                else pref.get("left_run_id")
            )
            if run_agent.get(str(loser_id or "")) == agent_id:
                agents[agent_id]["pairwise_losses"] += 1

    def avg(values: list[float]):
        return round(sum(values) / len(values), 3) if values else None

    out_agents = []
    for agent in agents.values():
        total_ann = agent["annotations_up"] + agent["annotations_down"]
        series = []
        for day in sorted(agent["days"]):
            row = agent["days"][day]
            day_ann = row["annotations_up"] + row["annotations_down"]
            series.append({
                "date": day,
                "annotations_up": row["annotations_up"],
                "annotations_down": row["annotations_down"],
                "annotation_positive_rate": (
                    round(row["annotations_up"] / day_ann, 3) if day_ann else None
                ),
                "judge_average": avg(row["judge_scores"]),
                "judge_count": len(row["judge_scores"]),
                "thread_average": avg(row["thread_scores"]),
                "thread_count": len(row["thread_scores"]),
            })
        out_agents.append({
            "agent_id": agent["agent_id"],
            "agent_name": agent["agent_name"],
            "annotations_up": agent["annotations_up"],
            "annotations_down": agent["annotations_down"],
            "annotation_positive_rate": (
                round(agent["annotations_up"] / total_ann, 3) if total_ann else None
            ),
            "judge_average": avg(agent["judge_scores"]),
            "judge_count": len(agent["judge_scores"]),
            "thread_average": avg(agent["thread_scores"]),
            "thread_count": len(agent["thread_scores"]),
            "pairwise_wins": agent["pairwise_wins"],
            "pairwise_losses": agent["pairwise_losses"],
            "pairwise_ties": agent["pairwise_ties"],
            "series": series,
        })
    out_agents.sort(key=lambda a: str(a.get("agent_name") or a["agent_id"]))
    return {"days": days, "since": since, "agents": out_agents}


def list_prompt_experiments(db: AnyDB, workspace_id: str, limit: int = 20) -> list[dict]:
    rows = db.query(PROMPT_EXPERIMENTS, "workspace_id", str(workspace_id))
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return rows[:limit]


async def run_prompt_experiment(
    db: AnyDB, workspace_id: str,
    prompt_id: str, agent_id: str, suite_id: str,
    model_name: str | None = None,
    created_by: str = "",
) -> dict:
    """Staging vs production over one dataset, side by side.

    Both arms run the same suite through the same agent; only the
    prompt label bound for the run differs, and the stored agent
    row is never rewritten. Pass rate, average score and cost come
    from the two eval run summaries, so the comparison is the real
    spend, not an estimate. The guest demo never spends.
    """
    ws = _workspace(db, workspace_id)
    if ws.get("is_demo"):
        raise QualityError(
            "Prompt experiments never run in the guest demo workspace", 403
        )
    prompt = db.get(PROMPTS, str(prompt_id))
    if prompt is None or str(prompt.get("workspace_id") or "") != str(workspace_id):
        raise QualityError("Prompt not found", 404)
    labels = prompt.get("labels") or {}
    missing = [name for name in ("staging", "production") if not labels.get(name)]
    if missing:
        raise QualityError(
            "Promote a version to " + " and ".join(missing)
            + " first: an experiment needs both labels"
        )
    agent = db.get(AGENTS, str(agent_id))
    if agent is None or str(agent.get("workspace_id") or "") != str(workspace_id):
        raise QualityError("Agent not found", 404)
    suite = db.get(EVAL_SUITES, str(suite_id))
    if suite is None or str(suite.get("workspace_id") or "") != str(workspace_id):
        raise QualityError("Suite not found", 404)
    if not (suite.get("test_cases") or []):
        raise QualityError("The suite has no test cases to run")

    from app.services import eval_service

    experiment_id = new_id()
    arms = {}
    for label in ("production", "staging"):
        eval_run = eval_service.create_eval_run(
            db, str(workspace_id), str(suite_id),
            agent_id=str(agent_id), model_name=model_name,
            prompt_id=str(prompt_id), prompt_label=label,
            experiment_id=experiment_id,
        )
        finished = await eval_service.execute_eval_run(db, str(eval_run["id"]))
        summary = finished.get("summary") or {}
        arms[label] = {
            "label": label,
            "prompt_version": int(labels[label]),
            "eval_run_id": str(finished["id"]),
            "status": finished.get("status"),
            "pass_rate": summary.get("pass_rate"),
            "avg_score": summary.get("avg_score"),
            "passed": summary.get("passed"),
            "total": summary.get("total"),
            "total_cost_usd": summary.get("total_cost_usd", 0.0),
            "total_tokens": summary.get("total_tokens", 0),
            "code_evaluators": summary.get("code_evaluators"),
        }
    staging_rate = arms["staging"].get("pass_rate") or 0
    production_rate = arms["production"].get("pass_rate") or 0
    row = {
        "id": experiment_id,
        "workspace_id": str(workspace_id),
        "prompt_id": str(prompt_id),
        "prompt_name": prompt.get("name"),
        "agent_id": str(agent_id),
        "agent_name": agent.get("name"),
        "suite_id": str(suite_id),
        "suite_name": suite.get("name"),
        "arms": arms,
        "pass_rate_delta": round(staging_rate - production_rate, 1),
        "cost_delta_usd": round(
            float(arms["staging"].get("total_cost_usd") or 0.0)
            - float(arms["production"].get("total_cost_usd") or 0.0),
            8,
        ),
        "created_by": str(created_by),
        "created_at": now_iso(),
    }
    db.add(PROMPT_EXPERIMENTS, row)
    return row
