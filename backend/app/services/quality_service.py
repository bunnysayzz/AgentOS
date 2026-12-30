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

from app.core.collections import RUNS, TOOLS, WORKSPACES
from app.core.db import AnyDB, new_id, now_iso

logger = logging.getLogger(__name__)

DEFAULT_ONLINE_EVAL = {
    "enabled": False,
    "sample_percent": 10,
    "daily_budget_usd": 1.0,
    "model_name": None,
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
    for key in ("enabled", "sample_percent", "daily_budget_usd", "model_name"):
        if key in patch and patch[key] is not None:
            online[key] = patch[key]
    if "model_name" in patch and patch["model_name"] is None:
        online["model_name"] = None
    online["enabled"] = bool(online["enabled"])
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
        scored = run.get("online_eval") or {}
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
