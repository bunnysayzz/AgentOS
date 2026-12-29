"""Logs management: canonical events, redaction, sinks, delivery.

Two planes, one emitter. The audit plane stays in the database and is
never sampled or dropped; a copy rides this pipeline to external sinks.
The observability plane is async: emit() writes the local capped store
and enqueues per sink, it never waits on a network call, so a dead sink
can never slow or fail a run. Delivery is at-least-once with a DB
outbox, bounded queues, retry with backoff, a circuit breaker and a
dead-letter collection with replay. Dropped, rejected and dead counts
are kept and shown, silent loss is a bug here.

Sink secrets are encrypted at rest and never returned by any API.
Ambient identity comes from env tokens when the operator provides them
(GCP/Azure bearer token, AWS keys); a pasted encrypted secret is the
fallback. Native cloud SDK OAuth flows are not bundled, see docs/LOGS.md.
"""

import base64
import csv
import hashlib
import hmac
import io
import json
import logging
import os
import random
import re
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlparse

from app.core.collections import LOG_DEAD_LETTERS, LOG_EVENTS, LOG_OUTBOX, LOG_SINKS
from app.core.config import settings
from app.core.db import now_iso, stamp

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
SEVERITIES = ("debug", "info", "warning", "error", "critical")
SEVERITY_RANK = {name: i for i, name in enumerate(SEVERITIES)}
CAPTURE_LEVELS = ("none", "redacted", "full")
SINK_TYPES = (
    "stdout", "file", "webhook", "otlp", "s3", "loki", "clickhouse",
    "opensearch", "gcp_logging", "gcp_bigquery", "azure_logs",
    "azure_adx", "aws_cloudwatch", "aws_s3_athena",
)
# Honest capability flags: only local and Loki tail natively, the rest
# are write routes and the UI polls the local store for them.
CAPABILITIES = {
    "local": {"native_tail": True, "full_text": True, "aggregations": True},
    "loki": {"native_tail": True, "full_text": False, "aggregations": True},
}
DEFAULT_CAPABILITY = {"native_tail": False, "full_text": False, "aggregations": False}

MAX_ATTRIBUTES = 32
MAX_ATTR_VALUE_CHARS = 1024
MAX_MESSAGE_CHARS = 4000
MAX_EVENT_BYTES = 64 * 1024
CONTENT_KEYS = {
    "prompt", "output", "input", "body", "tool_args", "tool_result",
    "completion", "messages", "content", "response", "request_body",
}
SECRET_KEY_HINTS = (
    "password", "passwd", "secret", "token", "api_key", "apikey",
    "authorization", "cookie", "credential", "private_key", "otp",
    "totp", "session", "auth", "signature", "access_key",
)

# ─── Redaction ────────────────────────────────────────────────────────

_PATTERNS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S), "[redacted]"),
    (re.compile(r"(?i)\b(authorization|cookie|set-cookie)\s*[:=]\s*[^\s,;]+(?:\s+[^\s,;]+)?"), r"\1: [redacted]"),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-+/=]{8,}"), "Bearer [redacted]"),
    (re.compile(r"(?i)\bBasic\s+[A-Za-z0-9+/=]{8,}"), "Basic [redacted]"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{4,}\b"), "[redacted-jwt]"),
    (re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_\-]{12,}\b"), "[redacted]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[redacted]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), "[redacted]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b"), "[redacted]"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}\b"), "[redacted]"),
    (re.compile(r"(?i)\b(password|passwd|secret|token|api[_-]?key|totp|otp|credential|access[_-]?key)\s*[:=]\s*[^\s,;\"']+"), r"\1=[redacted]"),
    (re.compile(r"(?i)([?&](?:x-amz-signature|signature|sig|token|access_token|key|password)=)[^&\s\"']+"), r"\1[redacted]"),
]


def redact_text(text):
    if not isinstance(text, str):
        return text
    out = text
    for pattern, replacement in _PATTERNS:
        out = pattern.sub(replacement, out)
    return out


def redact_value(value, depth=0):
    if depth > 4:
        return "[truncated]"
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            lowered = str(key).lower()
            if any(hint in lowered for hint in SECRET_KEY_HINTS):
                out[key] = "[redacted]"
            else:
                out[key] = redact_value(item, depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [redact_value(item, depth + 1) for item in value[:50]]
    if isinstance(value, str):
        return redact_text(value)
    return value


def _cap_attributes(attributes, capture):
    attrs = dict(attributes or {})
    if capture == "none":
        attrs = {k: v for k, v in attrs.items() if str(k).lower() not in CONTENT_KEYS}
    capped = {}
    truncated = False
    for key in list(attrs.keys())[:MAX_ATTRIBUTES]:
        value = redact_value(attrs[key])
        if isinstance(value, str) and len(value) > MAX_ATTR_VALUE_CHARS:
            value = value[:MAX_ATTR_VALUE_CHARS] + "... [truncated]"
            truncated = True
        capped[str(key)[:64]] = value
    if len(attrs) > MAX_ATTRIBUTES:
        truncated = True
    return capped, truncated


def env_config():
    """Headless env config. Env sinks win over Settings sinks."""
    sinks = []
    raw = os.environ.get("AGENTOS_LOG_SINKS", "").strip()
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                sinks = [s for s in parsed if isinstance(s, dict) and s.get("type") in SINK_TYPES]
        except ValueError:
            logger.warning("AGENTOS_LOG_SINKS is not valid JSON, ignoring it")
    return {
        "level": (os.environ.get("AGENTOS_LOG_LEVEL") or "debug").lower(),
        "capture": (os.environ.get("AGENTOS_LOG_CAPTURE") or "redacted").lower(),
        "retention_days": _int_env("AGENTOS_LOG_RETENTION_DAYS", 30),
        "queue_size": _int_env("AGENTOS_LOG_QUEUE_SIZE", 1000),
        "spool_path": os.environ.get("AGENTOS_LOG_SPOOL_PATH") or "data/log-spool",
        "local_max_events": _int_env("AGENTOS_LOG_LOCAL_MAX_EVENTS", 50000),
        "sinks": sinks,
        "env_sinks_active": bool(sinks),
    }


def _int_env(name, default):
    try:
        return int(os.environ.get(name) or default)
    except ValueError:
        return default


def _hash_user(user_id):
    if not user_id:
        return None
    return hashlib.sha256(str(user_id).encode()).hexdigest()[:16]


def build_event(
    event_type,
    *,
    severity="info",
    component="app",
    message="",
    workspace_id=None,
    user_id=None,
    agent_id=None,
    team_id=None,
    orchestrator_id=None,
    workflow_id=None,
    run_id=None,
    trace_id=None,
    span_id=None,
    tool_name=None,
    provider=None,
    model=None,
    duration_ms=None,
    attributes=None,
    body=None,
    capture=None,
    guest=False,
    plane="observability",
    sequence=None,
):
    """Canonical schema v1 event. Workspace is server-derived by callers,
    never taken from a client payload."""
    cfg = env_config()
    level = severity if severity in SEVERITY_RANK else "info"
    capture_level = capture if capture in CAPTURE_LEVELS else cfg["capture"]
    if capture_level not in CAPTURE_LEVELS:
        capture_level = "redacted"
    if guest:
        capture_level = "none"
    attrs, truncated = _cap_attributes(attributes, capture_level)
    clean_message = redact_text(str(message or ""))[:MAX_MESSAGE_CHARS]
    clean_body = None
    if body is not None and capture_level != "none":
        clean_body = redact_value(body)
        if isinstance(clean_body, str) and len(clean_body) > MAX_ATTR_VALUE_CHARS * 4:
            clean_body = clean_body[: MAX_ATTR_VALUE_CHARS * 4] + "... [truncated]"
            truncated = True
    event = {
        "schema_version": SCHEMA_VERSION,
        "event_id": str(uuid.uuid4()),
        "event_type": str(event_type)[:120],
        "occurred_at": now_iso(),
        "recorded_at": now_iso(),
        "severity": level,
        "service": "agentos",
        "component": str(component or "app")[:64],
        "env": os.environ.get("AGENTOS_ENV") or settings.AGENTOS_MODE,
        "app_version": settings.VERSION,
        "workspace_id": str(workspace_id) if workspace_id else None,
        "user_id_hash": _hash_user(user_id),
        "agent_id": str(agent_id) if agent_id else None,
        "team_id": str(team_id) if team_id else None,
        "orchestrator_id": str(orchestrator_id) if orchestrator_id else None,
        "workflow_id": str(workflow_id) if workflow_id else None,
        "run_id": str(run_id) if run_id else None,
        "trace_id": trace_id,
        "span_id": span_id,
        "sequence": sequence,
        "tool_name": tool_name,
        "provider": provider,
        "model": model,
        "duration_ms": duration_ms,
        "message": clean_message,
        "body": clean_body,
        "attributes": attrs,
        "capture_level": capture_level,
        "redaction_applied": True,
        "plane": plane,
        "truncated": truncated,
    }
    raw = json.dumps(event, default=str).encode()
    if len(raw) > MAX_EVENT_BYTES:
        event["attributes"] = {}
        event["body"] = None
        event["truncated"] = True
        raw = json.dumps(event, default=str).encode()
    event["bytes"] = len(raw)
    return event


# ─── Sink config ──────────────────────────────────────────────────────

_sink_cache = {"at": 0.0, "sinks": []}
_lock = threading.Lock()
_queues = {}          # sink_id -> deque of (outbox_id, event)
_counters = {}        # sink_id -> dict dropped/rejected/dead/delivered
_circuit = {}         # sink_id -> {"failures": n, "open_until": ts}
_alert_fired = {}     # rule -> ts
_worker_started = False
_db_factory = None
# Injectable transport for tests: fn(method, url, headers, body) -> status
transport = None
stdout_writer = None
sleep_fn = time.sleep


def reset_state():
    """Test hook: clear queues, counters, circuits and the sink cache."""
    with _lock:
        _queues.clear()
        _counters.clear()
        _circuit.clear()
        _alert_fired.clear()
        _sink_cache.update({"at": 0.0, "sinks": []})


def register_db_factory(factory):
    global _db_factory
    _db_factory = factory


def _counter(sink_id):
    return _counters.setdefault(
        sink_id, {"dropped": 0, "rejected": 0, "dead": 0, "delivered": 0, "sampled": 0}
    )


def counters():
    return {k: dict(v) for k, v in _counters.items()}


def queue_depths():
    return {k: len(v) for k, v in _queues.items()}


def _encrypt(secret):
    from app.services.secret_service import encrypt_value

    return encrypt_value(secret)


def _decrypt(encrypted):
    if not encrypted:
        return None
    try:
        from app.services.secret_service import decrypt_value

        return decrypt_value(encrypted)
    except Exception:  # noqa: BLE001 - a bad key must not crash delivery
        return None


def normalize_sink(raw, *, source="settings"):
    config = dict(raw.get("config") or {})
    # Secrets never live in config, strip anything secret-shaped.
    for key in list(config.keys()):
        if any(hint in str(key).lower() for hint in SECRET_KEY_HINTS):
            config.pop(key, None)
    return {
        "id": str(raw.get("id") or uuid.uuid4()),
        "name": str(raw.get("name") or raw.get("type") or "sink")[:80],
        "type": raw.get("type"),
        "enabled": bool(raw.get("enabled", True)),
        "level": raw.get("level") if raw.get("level") in SEVERITY_RANK else "info",
        "sampling_rate": min(1.0, max(0.0, float(raw.get("sampling_rate", 1.0) or 0))),
        "retention_days": int(raw.get("retention_days") or 30),
        "daily_byte_cap": int(raw.get("daily_byte_cap") or 0),
        "config": config,
        "source": source,
        "has_secret": bool(raw.get("secret_encrypted") or raw.get("secret")),
        "health": raw.get("health") or "unknown",
        "last_test_at": raw.get("last_test_at"),
        "last_error": raw.get("last_error"),
        "last_delivered_at": raw.get("last_delivered_at"),
        "bytes_today": int(raw.get("bytes_today") or 0),
        "bytes_day": raw.get("bytes_day"),
        "created_at": raw.get("created_at"),
        "updated_at": raw.get("updated_at"),
    }


def public_sink(sink):
    out = normalize_sink(sink, source=sink.get("source") or "settings")
    out["capabilities"] = CAPABILITIES.get(out["type"], DEFAULT_CAPABILITY)
    out["counters"] = dict(_counter(out["id"]))
    out["queue_depth"] = len(_queues.get(out["id"], ()))
    gb = out["bytes_today"] / 1e9
    out["gb_today_estimate"] = round(gb, 6)
    return out


def list_sinks(db, *, use_cache=False):
    cfg = env_config()
    if cfg["env_sinks_active"]:
        sinks = []
        for i, raw in enumerate(cfg["sinks"]):
            sink = normalize_sink({**raw, "id": raw.get("id") or f"env-{i}"}, source="env")
            sink["_env_secret"] = raw.get("secret") or os.environ.get(
                f"AGENTOS_LOG_SINK_{sink['name'].upper().replace('-', '_')}_TOKEN"
            )
            sinks.append(sink)
        return sinks
    now = time.time()
    if use_cache and now - _sink_cache["at"] < 5:
        return list(_sink_cache["sinks"])
    rows = db.query(LOG_SINKS)
    sinks = [normalize_sink(r) | {"secret_encrypted": r.get("secret_encrypted")} for r in rows]
    with _lock:
        _sink_cache.update({"at": now, "sinks": sinks})
    return sinks


def _invalidate_cache():
    with _lock:
        _sink_cache.update({"at": 0.0, "sinks": []})


def create_sink(db, payload, *, user_id=None):
    if payload.get("type") not in SINK_TYPES:
        raise ValueError(f"unknown sink type {payload.get('type')!r}")
    sink = normalize_sink(payload)
    row = stamp({**sink, "secret_encrypted": _encrypt(payload["secret"]) if payload.get("secret") else None})
    row.pop("has_secret", None)
    db.add(LOG_SINKS, row)
    _invalidate_cache()
    _audit(db, "logs.sink.created", user_id, sink["id"], {"type": sink["type"], "name": sink["name"]})
    return public_sink(row)


def update_sink(db, sink_id, payload, *, user_id=None):
    row = db.get(LOG_SINKS, sink_id)
    if row is None:
        return None
    merged = {**row, **{k: v for k, v in payload.items() if k not in ("secret", "id", "type")}}
    sink = normalize_sink(merged)
    row.update(sink)
    row.pop("has_secret", None)
    if payload.get("secret"):
        row["secret_encrypted"] = _encrypt(payload["secret"])
    if payload.get("clear_secret"):
        row["secret_encrypted"] = None
    db.set(LOG_SINKS, sink_id, row)
    _invalidate_cache()
    _audit(db, "logs.sink.updated", user_id, sink_id, {"type": sink["type"], "enabled": sink["enabled"]})
    return public_sink(row)


def delete_sink(db, sink_id, *, user_id=None):
    row = db.get(LOG_SINKS, sink_id)
    if row is None:
        return False
    db.delete(LOG_SINKS, sink_id)
    _invalidate_cache()
    _audit(db, "logs.sink.deleted", user_id, sink_id, {"type": row.get("type")})
    return True


def _audit(db, action, user_id, resource_id, details):
    try:
        from app.services import audit_service

        audit_service.record_security_event(
            db, action, user_id=user_id, resource_type="log_sink",
            resource_id=resource_id, details=details,
        )
    except Exception:  # noqa: BLE001
        logger.warning("log sink audit failed for %s", action)


def resolve_secret(sink):
    """Pasted encrypted secret first, then ambient env identity."""
    if sink.get("_env_secret"):
        return sink["_env_secret"]
    pasted = _decrypt(sink.get("secret_encrypted"))
    if pasted:
        return pasted
    sink_type = sink.get("type")
    if sink_type in ("gcp_logging", "gcp_bigquery"):
        return os.environ.get("AGENTOS_LOG_GCP_TOKEN") or os.environ.get("GOOGLE_OAUTH_ACCESS_TOKEN")
    if sink_type in ("azure_logs", "azure_adx"):
        return os.environ.get("AGENTOS_LOG_AZURE_TOKEN") or os.environ.get("AZURE_ACCESS_TOKEN")
    if sink_type in ("aws_cloudwatch", "s3", "aws_s3_athena"):
        key = os.environ.get("AWS_ACCESS_KEY_ID")
        secret = os.environ.get("AWS_SECRET_ACCESS_KEY")
        if key and secret:
            token = os.environ.get("AWS_SESSION_TOKEN")
            return f"{key}:{secret}:{token}" if token else f"{key}:{secret}"
    return None


# ─── Sampling and routing ─────────────────────────────────────────────

NEVER_SAMPLE_PREFIXES = ("approval.", "budget.", "auth.", "security.", "sink.", "logs.")


def should_sample_out(event, sink):
    """True when this event is sampled away for this sink. Audit, error,
    approval and budget events are never sampled."""
    if event.get("plane") == "audit":
        return False
    if SEVERITY_RANK.get(event.get("severity"), 1) >= SEVERITY_RANK["error"]:
        return False
    if str(event.get("event_type") or "").startswith(NEVER_SAMPLE_PREFIXES):
        return False
    rate = float(sink.get("sampling_rate", 1.0))
    if rate >= 1.0:
        return False
    if rate <= 0:
        return True
    digest = int(hashlib.sha256(str(event["event_id"]).encode()).hexdigest()[:8], 16)
    return (digest % 10000) / 10000.0 >= rate


def _sink_accepts(event, sink):
    if not sink.get("enabled"):
        return False
    if SEVERITY_RANK.get(event.get("severity"), 1) < SEVERITY_RANK.get(sink.get("level"), 1):
        return False
    return True


# ─── Emit ─────────────────────────────────────────────────────────────


def emit(db, event_type, **kwargs):
    """Build, store locally and enqueue. Never raises, never waits on a
    sink. Returns the event, or None when the local store failed."""
    try:
        event = build_event(event_type, **kwargs)
    except Exception as exc:  # noqa: BLE001
        logger.warning("log event build failed for %s: %s", event_type, exc)
        return None
    try:
        row = stamp(dict(event))
        row["id"] = event["event_id"]
        db.add(LOG_EVENTS, row)
    except Exception as exc:  # noqa: BLE001 - logging must not fail a run
        logger.warning("local log store write failed: %s", exc)
        _counter("local")["dropped"] += 1
        return event
    try:
        cfg = env_config()
        for sink in list_sinks(db, use_cache=True):
            if not _sink_accepts(event, sink):
                continue
            if should_sample_out(event, sink):
                _counter(sink["id"])["sampled"] += 1
                continue
            _enqueue(db, sink, event, cfg["queue_size"])
    except Exception as exc:  # noqa: BLE001
        logger.warning("log enqueue failed: %s", exc)
    _ensure_worker()
    return event


def _enqueue(db, sink, event, queue_size):
    sink_id = sink["id"]
    with _lock:
        queue = _queues.setdefault(sink_id, deque())
        if len(queue) >= max(1, queue_size):
            queue.popleft()  # drop oldest, counted
            _counter(sink_id)["dropped"] += 1
    outbox_id = None
    if sink.get("source") != "env":
        try:
            row = stamp({
                "sink_id": sink_id, "event_id": event["event_id"],
                "event": event, "status": "pending", "attempts": 0,
            })
            db.add(LOG_OUTBOX, row)
            outbox_id = row["id"]
        except Exception as exc:  # noqa: BLE001
            logger.warning("log outbox write failed: %s", exc)
    with _lock:
        _queues.setdefault(sink_id, deque()).append((outbox_id, event))


def recover_outbox(db):
    """Reload pending outbox rows into queues after a restart."""
    loaded = 0
    for row in db.query(LOG_OUTBOX, "status", "pending"):
        sink_id = row.get("sink_id")
        with _lock:
            queue = _queues.setdefault(sink_id, deque())
            if any(item[0] == row["id"] for item in queue):
                continue
            queue.append((row["id"], row.get("event") or {}))
        loaded += 1
    return loaded


def _ensure_worker():
    global _worker_started
    if _worker_started or _db_factory is None or "PYTEST_CURRENT_TEST" in os.environ:
        return
    _worker_started = True
    thread = threading.Thread(target=_worker_loop, name="agentos-logs", daemon=True)
    thread.start()


def _worker_loop():
    while True:
        time.sleep(1.0)
        try:
            if _db_factory is None:
                continue
            db = _db_factory()
            for sink in list_sinks(db, use_cache=True):
                if _queues.get(sink["id"]):
                    flush_sink(db, sink)
        except Exception as exc:  # noqa: BLE001
            logger.warning("log worker tick failed: %s", exc)


# ─── Adapters ─────────────────────────────────────────────────────────
# Each adapter is a pure request builder so tests can assert payload
# shapes with a fake transport. Delivery goes through _send_http which
# applies the SSRF guard to custom endpoints.


def _json_bytes(payload):
    return json.dumps(payload, default=str).encode()


def _jsonl(events):
    return ("\n".join(json.dumps(e, default=str) for e in events) + "\n").encode()


def _bearer(secret):
    return {"Authorization": f"Bearer {secret}"} if secret else {}


def _basic(secret):
    if not secret:
        return {}
    if ":" in secret and not secret.startswith("Basic "):
        token = base64.b64encode(secret.encode()).decode()
        return {"Authorization": f"Basic {token}"}
    return _bearer(secret)


def sigv4_headers(method, url, body, *, access_key, secret_key, region, service, session_token=None, now=None):
    """AWS Signature Version 4 headers for one request."""
    parsed = urlparse(url)
    now = now or datetime.now(timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(body).hexdigest()
    headers = {
        "host": parsed.netloc,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }
    if session_token:
        headers["x-amz-security-token"] = session_token
    signed = ";".join(sorted(headers.keys()))
    canonical_headers = "".join(f"{k}:{headers[k]}\n" for k in sorted(headers.keys()))
    canonical_uri = quote(parsed.path or "/", safe="/~")
    canonical = "\n".join([
        method, canonical_uri, parsed.query, canonical_headers, signed, payload_hash,
    ])
    scope = f"{date_stamp}/{region}/{service}/aws4_request"
    to_sign = "\n".join([
        "AWS4-HMAC-SHA256", amz_date, scope,
        hashlib.sha256(canonical.encode()).hexdigest(),
    ])

    def _hmac(key, msg):
        return hmac.new(key, msg.encode(), hashlib.sha256).digest()

    key = _hmac(("AWS4" + secret_key).encode(), date_stamp)
    key = _hmac(key, region)
    key = _hmac(key, service)
    key = _hmac(key, "aws4_request")
    signature = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    out = {
        "Authorization": (
            f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
            f"SignedHeaders={signed}, Signature={signature}"
        ),
        "X-Amz-Date": amz_date,
        "X-Amz-Content-Sha256": payload_hash,
    }
    if session_token:
        out["X-Amz-Security-Token"] = session_token
    return out


def _aws_keys(secret):
    parts = (secret or "").split(":", 2)
    if len(parts) < 2 or not parts[0] or not parts[1]:
        raise ValueError("AWS sink secret must be access_key:secret_key[:session_token]")
    return parts[0], parts[1], parts[2] if len(parts) > 2 else None


def _s3_request(sink, events, secret, *, athena=False):
    config = sink.get("config") or {}
    bucket = config.get("bucket")
    if not bucket:
        raise ValueError("s3 sink needs config.bucket")
    region = config.get("region") or "us-east-1"
    endpoint = (config.get("endpoint") or f"https://s3.{region}.amazonaws.com").rstrip("/")
    now = datetime.now(timezone.utc)
    prefix = (config.get("prefix") or "agentos-logs").strip("/")
    partition = f"dt={now:%Y-%m-%d}/" if athena else f"{now:%Y/%m/%d/%H}/"
    key = f"{prefix}/{partition}{uuid.uuid4()}.jsonl"
    url = f"{endpoint}/{bucket}/{key}"
    body = _jsonl(events)
    access_key, secret_key, token = _aws_keys(secret)
    headers = sigv4_headers(
        "PUT", url, body, access_key=access_key, secret_key=secret_key,
        region=region, service="s3", session_token=token,
    )
    headers["Content-Type"] = "application/x-ndjson"
    return "PUT", url, headers, body


def build_request(sink, events, secret):
    """(method, url, headers, body) for one batch. stdout/file return
    method LOCAL and are handled by the flusher."""
    sink_type = sink["type"]
    config = sink.get("config") or {}
    endpoint = (config.get("endpoint") or "").rstrip("/")

    if sink_type in ("stdout", "file"):
        return "LOCAL", sink_type, {}, _jsonl(events)

    if sink_type == "webhook":
        if not endpoint:
            raise ValueError("webhook sink needs config.endpoint")
        body = _json_bytes({"events": events})
        headers = {"Content-Type": "application/json"}
        if secret:
            digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
            headers["X-AgentOS-Signature"] = f"sha256={digest}"
        return "POST", endpoint, headers, body

    if sink_type == "otlp":
        if not endpoint:
            raise ValueError("otlp sink needs config.endpoint")
        url = endpoint if endpoint.endswith("/v1/logs") else endpoint + "/v1/logs"
        severity_numbers = {"debug": 5, "info": 9, "warning": 13, "error": 17, "critical": 21}
        records = []
        for event in events:
            attrs = [
                {"key": k, "value": {"stringValue": str(v)[:512]}}
                for k, v in {
                    "event_type": event.get("event_type"),
                    "component": event.get("component"),
                    "workspace_id": event.get("workspace_id"),
                    "run_id": event.get("run_id"),
                    "agent_id": event.get("agent_id"),
                    "tool_name": event.get("tool_name"),
                    "gen_ai.provider.name": event.get("provider"),
                    "gen_ai.request.model": event.get("model"),
                }.items() if v
            ]
            records.append({
                "timeUnixNano": str(int(_parse_ts(event.get("occurred_at")).timestamp() * 1e9)),
                "severityNumber": severity_numbers.get(event.get("severity"), 9),
                "severityText": str(event.get("severity") or "info").upper(),
                "body": {"stringValue": event.get("message") or ""},
                "attributes": attrs,
                "traceId": event.get("trace_id") or "",
                "spanId": event.get("span_id") or "",
            })
        body = _json_bytes({"resourceLogs": [{
            "resource": {"attributes": [
                {"key": "service.name", "value": {"stringValue": "agentos"}},
                {"key": "service.version", "value": {"stringValue": settings.VERSION}},
            ]},
            "scopeLogs": [{"scope": {"name": "agentos.logs"}, "logRecords": records}],
        }]})
        headers = {"Content-Type": "application/json", **_bearer(secret)}
        return "POST", url, headers, body

    if sink_type == "loki":
        if not endpoint:
            raise ValueError("loki sink needs config.endpoint")
        streams = {}
        for event in events:
            # Labels stay low cardinality on purpose. IDs ride as
            # structured metadata, never as labels.
            labels = {
                "service": "agentos",
                "component": str(event.get("component") or "app"),
                "level": str(event.get("severity") or "info"),
                "env": str(event.get("env") or "shared"),
            }
            key = tuple(sorted(labels.items()))
            metadata = {
                k: str(event[k]) for k in ("workspace_id", "run_id", "agent_id", "event_id")
                if event.get(k)
            }
            value = [
                str(int(_parse_ts(event.get("occurred_at")).timestamp() * 1e9)),
                json.dumps(event, default=str),
                metadata,
            ]
            streams.setdefault(key, {"stream": labels, "values": []})["values"].append(value)
        body = _json_bytes({"streams": list(streams.values())})
        headers = {
            "Content-Type": "application/json",
            "X-Scope-OrgID": str(config.get("tenant") or "agentos"),
            **_basic(secret),
        }
        return "POST", endpoint + "/loki/api/v1/push", headers, body

    if sink_type == "clickhouse":
        if not endpoint:
            raise ValueError("clickhouse sink needs config.endpoint")
        database = config.get("database") or "agentos"
        table = config.get("table") or "log_events"
        query = quote(f"INSERT INTO {database}.{table} FORMAT JSONEachRow")
        headers = {"Content-Type": "application/x-ndjson"}
        if secret and ":" in secret:
            user, password = secret.split(":", 1)
            headers["X-ClickHouse-User"] = user
            headers["X-ClickHouse-Key"] = password
        return "POST", f"{endpoint}/?query={query}", headers, _jsonl(events)

    if sink_type == "opensearch":
        if not endpoint:
            raise ValueError("opensearch sink needs config.endpoint")
        index = config.get("index") or "agentos-logs"
        lines = []
        for event in events:
            lines.append(json.dumps({"index": {"_index": index, "_id": event["event_id"]}}))
            lines.append(json.dumps({**event, "@timestamp": event.get("occurred_at")}, default=str))
        body = ("\n".join(lines) + "\n").encode()
        headers = {"Content-Type": "application/x-ndjson", **_basic(secret)}
        return "POST", f"{endpoint}/{index}/_bulk", headers, body

    if sink_type == "gcp_logging":
        project = config.get("project")
        if not project:
            raise ValueError("gcp_logging sink needs config.project")
        log_name = config.get("log_name") or "agentos"
        severity_map = {"debug": "DEBUG", "info": "INFO", "warning": "WARNING",
                        "error": "ERROR", "critical": "CRITICAL"}
        entries = [{
            "logName": f"projects/{project}/logs/{log_name}",
            "resource": {"type": "global"},
            "severity": severity_map.get(event.get("severity"), "INFO"),
            "timestamp": event.get("occurred_at"),
            "jsonPayload": event,
            "labels": {"component": str(event.get("component") or "app")},
        } for event in events]
        url = endpoint or "https://logging.googleapis.com/v2/entries:write"
        headers = {"Content-Type": "application/json", **_bearer(secret)}
        return "POST", url, headers, _json_bytes({"entries": entries})

    if sink_type == "gcp_bigquery":
        project, dataset, table = config.get("project"), config.get("dataset"), config.get("table")
        if not (project and dataset and table):
            raise ValueError("gcp_bigquery sink needs config.project, dataset and table")
        url = endpoint or (
            f"https://bigquery.googleapis.com/bigquery/v2/projects/{project}"
            f"/datasets/{dataset}/tables/{table}/insertAll"
        )
        rows = [{"insertId": e["event_id"], "json": e} for e in events]
        headers = {"Content-Type": "application/json", **_bearer(secret)}
        return "POST", url, headers, _json_bytes({"rows": rows, "skipInvalidRows": True})

    if sink_type == "azure_logs":
        dce, dcr, stream = config.get("dce_endpoint"), config.get("dcr_id"), config.get("stream")
        if not (dce and dcr and stream):
            raise ValueError("azure_logs sink needs config.dce_endpoint, dcr_id and stream")
        url = endpoint or (
            f"{str(dce).rstrip('/')}/dataCollectionRules/{dcr}"
            f"/streams/{stream}?api-version=2023-01-01"
        )
        rows = [{**e, "TimeGenerated": e.get("occurred_at")} for e in events]
        headers = {"Content-Type": "application/json", **_bearer(secret)}
        return "POST", url, headers, _json_bytes(rows)

    if sink_type == "azure_adx":
        cluster, database, table = config.get("cluster"), config.get("database"), config.get("table")
        if not (cluster and database and table):
            raise ValueError("azure_adx sink needs config.cluster, database and table")
        base = endpoint or f"https://{cluster}.kusto.windows.net"
        url = f"{base.rstrip('/')}/v1/rest/ingest/{database}/{table}?streamFormat=multijson"
        headers = {"Content-Type": "application/x-ndjson", **_bearer(secret)}
        return "POST", url, headers, _jsonl(events)

    if sink_type == "aws_cloudwatch":
        group, stream = config.get("log_group"), config.get("log_stream") or "agentos"
        if not group:
            raise ValueError("aws_cloudwatch sink needs config.log_group")
        region = config.get("region") or "us-east-1"
        url = endpoint or f"https://logs.{region}.amazonaws.com/"
        body = _json_bytes({
            "logGroupName": group,
            "logStreamName": stream,
            "logEvents": [{
                "timestamp": int(_parse_ts(e.get("occurred_at")).timestamp() * 1000),
                "message": json.dumps(e, default=str),
            } for e in events],
        })
        access_key, secret_key, token = _aws_keys(secret)
        headers = sigv4_headers(
            "POST", url, body, access_key=access_key, secret_key=secret_key,
            region=region, service="logs", session_token=token,
        )
        headers["Content-Type"] = "application/x-amz-json-1.1"
        headers["X-Amz-Target"] = "Logs_20140328.PutLogEvents"
        return "POST", url, headers, body

    if sink_type == "s3":
        return _s3_request(sink, events, secret)
    if sink_type == "aws_s3_athena":
        return _s3_request(sink, events, secret, athena=True)

    raise ValueError(f"unknown sink type {sink_type!r}")


def _parse_ts(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return datetime.now(timezone.utc)


def _send_http(sink, method, url, headers, body):
    if transport is not None:
        return transport(method, url, headers, body)
    import httpx

    from app.services.ssrf_guard import pinned_target

    config = sink.get("config") or {}
    target = pinned_target(url, allow_private=bool(config.get("allow_private_endpoint")) or None)
    merged = {**headers, **target.headers}
    with httpx.Client(timeout=10.0, follow_redirects=False, trust_env=False) as client:
        response = client.request(
            method, target.url, headers=merged, content=body,
            extensions=target.extensions,
        )
    return response.status_code


def _deliver_local(sink, body):
    if sink["type"] == "stdout":
        text = body.decode(errors="replace")
        if stdout_writer is not None:
            stdout_writer(text)
        else:
            print(text, end="")
        return 200
    # Rotating file under the allowed spool dir only.
    config = sink.get("config") or {}
    spool = Path(env_config()["spool_path"]).resolve()
    spool.mkdir(parents=True, exist_ok=True)
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", str(config.get("filename") or "agentos.log"))
    path = (spool / name).resolve()
    if spool not in path.parents and path != spool:
        raise ValueError("log file must stay under the spool dir")
    max_bytes = int(config.get("max_bytes") or 10 * 1024 * 1024)
    if path.exists() and path.stat().st_size + len(body) > max_bytes:
        rotated = path.with_suffix(path.suffix + ".1")
        if rotated.exists():
            rotated.unlink()
        path.rename(rotated)
    with path.open("ab") as handle:
        handle.write(body)
    return 200


# ─── Delivery ─────────────────────────────────────────────────────────


def _today():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _update_sink_health(db, sink, *, health, error=None, delivered_bytes=0):
    sink["health"] = health
    sink["last_error"] = (str(error)[:300] if error else None)
    if delivered_bytes:
        if sink.get("bytes_day") != _today():
            sink["bytes_day"] = _today()
            sink["bytes_today"] = 0
        sink["bytes_today"] = int(sink.get("bytes_today") or 0) + delivered_bytes
        sink["last_delivered_at"] = now_iso()
    if sink.get("source") == "env":
        return
    try:
        row = db.get(LOG_SINKS, sink["id"])
        if row is None:
            return
        for key in ("health", "last_error", "last_delivered_at", "bytes_today", "bytes_day", "last_test_at"):
            if key in sink:
                row[key] = sink[key]
        db.set(LOG_SINKS, sink["id"], row)
    except Exception as exc:  # noqa: BLE001
        logger.warning("sink health update failed: %s", exc)


def flush_sink(db, sink, *, max_batch=100, max_retries=3):
    """Deliver queued batches for one sink. Failures retry with backoff,
    then land in dead letters. Returns a small report dict."""
    sink_id = sink["id"]
    report = {"delivered": 0, "dead": 0, "rejected": 0, "skipped": None}
    circuit = _circuit.setdefault(sink_id, {"failures": 0, "open_until": 0.0})
    if circuit["open_until"] > time.time():
        report["skipped"] = "circuit_open"
        return report
    while True:
        with _lock:
            queue = _queues.get(sink_id) or deque()
            batch = [queue.popleft() for _ in range(min(max_batch, len(queue)))]
        if not batch:
            return report
        events = [event for _oid, event in batch]
        body_bytes = sum(int(e.get("bytes") or 0) for e in events)
        cap = int(sink.get("daily_byte_cap") or 0)
        used = int(sink.get("bytes_today") or 0) if sink.get("bytes_day") == _today() else 0
        if cap and used + body_bytes > cap:
            _counter(sink_id)["rejected"] += len(events)
            report["rejected"] += len(events)
            _finish_outbox(db, batch, delivered=False, reason="daily byte cap reached")
            _update_sink_health(db, sink, health="degraded", error="daily byte cap reached")
            continue
        error = None
        for attempt in range(max_retries):
            try:
                method, url, headers, body = build_request(sink, events, resolve_secret(sink))
                status = _deliver_local(sink, body) if method == "LOCAL" else _send_http(
                    sink, method, url, headers, body
                )
                if 200 <= int(status) < 300:
                    error = None
                    break
                error = f"sink returned HTTP {status}"
            except Exception as exc:  # noqa: BLE001 - delivery failure is data
                error = str(exc)[:300]
            if attempt + 1 < max_retries:
                sleep_fn(min(2.0, 0.05 * (2 ** attempt)) + random.uniform(0, 0.02))
        if error is None:
            circuit["failures"] = 0
            _counter(sink_id)["delivered"] += len(events)
            report["delivered"] += len(events)
            _finish_outbox(db, batch, delivered=True)
            _update_sink_health(db, sink, health="healthy", delivered_bytes=body_bytes)
        else:
            circuit["failures"] += 1
            if circuit["failures"] >= 3:
                circuit["open_until"] = time.time() + 60
            _counter(sink_id)["dead"] += len(events)
            report["dead"] += len(events)
            _finish_outbox(db, batch, delivered=False, reason=error, attempts=max_retries)
            _update_sink_health(db, sink, health="unhealthy", error=error)
            if circuit["open_until"] > time.time():
                report["skipped"] = "circuit_open"
                return report


def _finish_outbox(db, batch, *, delivered, reason=None, attempts=0):
    for outbox_id, event in batch:
        if not outbox_id:
            continue
        try:
            if delivered:
                db.delete(LOG_OUTBOX, outbox_id)
            else:
                row = stamp({
                    "sink_id": None, "event_id": event.get("event_id"),
                    "event": event, "reason": reason, "attempts": attempts,
                    "status": "dead",
                })
                outbox = db.get(LOG_OUTBOX, outbox_id)
                row["sink_id"] = (outbox or {}).get("sink_id")
                db.add(LOG_DEAD_LETTERS, row)
                db.delete(LOG_OUTBOX, outbox_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("log outbox finish failed: %s", exc)


def replay_dead_letters(db, sink_id=None, *, limit=200):
    """Re-enqueue dead letters and flush. Returns counts."""
    rows = db.query(LOG_DEAD_LETTERS)
    if sink_id:
        rows = [r for r in rows if r.get("sink_id") == sink_id]
    rows = rows[:limit]
    sinks = {s["id"]: s for s in list_sinks(db)}
    replayed = 0
    for row in rows:
        sink = sinks.get(row.get("sink_id"))
        if sink is None:
            continue
        _circuit.pop(sink["id"], None)
        _enqueue(db, sink, row.get("event") or {}, env_config()["queue_size"])
        db.delete(LOG_DEAD_LETTERS, row["id"])
        replayed += 1
    delivered = 0
    for sink in sinks.values():
        if _queues.get(sink["id"]):
            delivered += flush_sink(db, sink)["delivered"]
    return {"replayed": replayed, "delivered": delivered}


def test_sink(db, sink_id, *, user_id=None):
    """Send one synthetic event through the real adapter path."""
    sinks = {s["id"]: s for s in list_sinks(db)}
    sink = sinks.get(sink_id)
    if sink is None:
        return None
    event = build_event(
        "sink.test", severity="info", component="logs",
        message="AgentOS log sink test event",
        attributes={"sink_id": sink_id, "sink_type": sink["type"]},
    )
    sink["last_test_at"] = now_iso()
    try:
        method, url, headers, body = build_request(sink, [event], resolve_secret(sink))
        status = _deliver_local(sink, body) if method == "LOCAL" else _send_http(
            sink, method, url, headers, body
        )
        ok = 200 <= int(status) < 300
        error = None if ok else f"sink returned HTTP {status}"
    except Exception as exc:  # noqa: BLE001
        ok, error = False, str(exc)[:300]
    _update_sink_health(
        db, sink, health="healthy" if ok else "unhealthy", error=error,
        delivered_bytes=int(event.get("bytes") or 0) if ok else 0,
    )
    _audit(db, "logs.sink.tested", user_id, sink_id, {"ok": ok, "type": sink["type"]})
    emit(db, "sink.test", component="logs",
         message=f"Log sink test {'passed' if ok else 'failed'} for {sink['name']}",
         severity="info" if ok else "error",
         attributes={"sink_id": sink_id, "ok": ok})
    return {"ok": ok, "error": error, "health": sink["health"],
            "note": "Write accepted. Read-back verification needs read permission on the backend, not checked here."}


# ─── Query, stats, retention ──────────────────────────────────────────


def query_events(db, *, allowed_workspaces, include_system=False, filters=None,
                 cursor=None, limit=100, after_cursor=False):
    """Filtered local-store read. allowed_workspaces is server-derived;
    a forged workspace filter outside it simply matches nothing."""
    filters = filters or {}
    rows = db.query(LOG_EVENTS)
    wanted_ws = filters.get("workspace_id")
    out = []
    for row in rows:
        ws = row.get("workspace_id")
        if ws is None:
            if not include_system:
                continue
        elif ws not in allowed_workspaces:
            continue
        if wanted_ws and ws != wanted_ws:
            continue
        if filters.get("severity") and row.get("severity") != filters["severity"]:
            continue
        if filters.get("min_severity"):
            if SEVERITY_RANK.get(row.get("severity"), 1) < SEVERITY_RANK.get(filters["min_severity"], 0):
                continue
        if filters.get("component") and row.get("component") != filters["component"]:
            continue
        if filters.get("event_type") and not str(row.get("event_type") or "").startswith(filters["event_type"]):
            continue
        if filters.get("run_id") and row.get("run_id") != filters["run_id"]:
            continue
        if filters.get("agent_id") and row.get("agent_id") != filters["agent_id"]:
            continue
        if filters.get("search"):
            haystack = f"{row.get('message') or ''} {row.get('event_type') or ''}".lower()
            if filters["search"].lower() not in haystack:
                continue
        out.append(row)
    out.sort(key=lambda r: (r.get("occurred_at") or "", r.get("event_id") or ""))
    if cursor:
        if after_cursor:
            out = [r for r in out if (r.get("occurred_at") or "", r.get("event_id") or "") > tuple(cursor.split("|", 1))]
        else:
            out = [r for r in out if (r.get("occurred_at") or "", r.get("event_id") or "") < tuple(cursor.split("|", 1))]
    total = len(out)
    page = out[-limit:] if not after_cursor else out[:limit]
    next_cursor = None
    if page:
        edge = page[0] if not after_cursor else page[-1]
        next_cursor = f"{edge.get('occurred_at')}|{edge.get('event_id')}"
    return {"events": page, "total": total, "cursor": next_cursor}


def prune(db, *, retention_days=None):
    """Retention job hook: drop local events past retention and past the
    local cap. Audit rows live in their own collection, untouched."""
    cfg = env_config()
    days = retention_days if retention_days is not None else cfg["retention_days"]
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat().replace("+00:00", "Z")
    error_cutoff = (datetime.now(timezone.utc) - timedelta(days=max(days, 30))).isoformat().replace("+00:00", "Z")
    rows = db.query(LOG_EVENTS)
    deleted = 0
    kept = []
    for row in rows:
        limit = error_cutoff if SEVERITY_RANK.get(row.get("severity"), 1) >= SEVERITY_RANK["error"] else cutoff
        if (row.get("occurred_at") or "") < limit and row.get("plane") != "audit":
            db.delete(LOG_EVENTS, row["id"])
            deleted += 1
        else:
            kept.append(row)
    cap = cfg["local_max_events"]
    if len(kept) > cap:
        kept.sort(key=lambda r: r.get("occurred_at") or "")
        for row in kept[: len(kept) - cap]:
            if row.get("plane") == "audit":
                continue
            db.delete(LOG_EVENTS, row["id"])
            deleted += 1
    return {"deleted": deleted, "retention_days": days}


def evaluate_alerts(db, sinks):
    """Built-in alert rules, evaluated for stats. A firing rule writes
    one audit event per hour per rule."""
    alerts = []
    now = time.time()
    rows = db.query(LOG_EVENTS)
    hour_ago = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat().replace("+00:00", "Z")
    recent = [r for r in rows if (r.get("occurred_at") or "") >= hour_ago]
    errors = [r for r in recent if SEVERITY_RANK.get(r.get("severity"), 1) >= SEVERITY_RANK["error"]]
    if len(recent) >= 10 and len(errors) / max(1, len(recent)) > 0.2:
        alerts.append({"rule": "error_rate", "severity": "error",
                       "message": f"Error rate {len(errors)}/{len(recent)} in the last hour"})
    for sink in sinks:
        if sink.get("health") == "unhealthy":
            alerts.append({"rule": "sink_down", "severity": "error", "sink_id": sink["id"],
                           "message": f"Sink {sink['name']} is unhealthy: {sink.get('last_error') or 'unknown'}"})
        counts = _counter(sink["id"])
        if counts["dropped"] or counts["dead"]:
            alerts.append({"rule": "dropped_logs", "severity": "warning", "sink_id": sink["id"],
                           "message": f"Sink {sink['name']} dropped {counts['dropped']}, dead-lettered {counts['dead']}"})
        cap = int(sink.get("daily_byte_cap") or 0)
        if cap and int(sink.get("bytes_today") or 0) > cap * 0.8:
            alerts.append({"rule": "volume_cap", "severity": "warning", "sink_id": sink["id"],
                           "message": f"Sink {sink['name']} is past 80 percent of its daily byte cap"})
    for alert in alerts:
        key = alert["rule"] + str(alert.get("sink_id") or "")
        if now - _alert_fired.get(key, 0) > 3600:
            _alert_fired[key] = now
            _audit(db, "logs.alert", None, alert.get("sink_id"), {"rule": alert["rule"]})
    return alerts


def stats(db, *, allowed_workspaces, include_system=False):
    cfg = env_config()
    sinks = list_sinks(db)
    rows = db.query(LOG_EVENTS)
    day_ago = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat().replace("+00:00", "Z")
    visible = [
        r for r in rows
        if (r.get("workspace_id") in allowed_workspaces)
        or (include_system and r.get("workspace_id") is None)
    ]
    recent = [r for r in visible if (r.get("occurred_at") or "") >= day_ago]
    bytes_24h = sum(int(r.get("bytes") or 0) for r in recent)
    by_severity = {}
    by_component = {}
    for row in recent:
        by_severity[row.get("severity")] = by_severity.get(row.get("severity"), 0) + 1
        by_component[row.get("component")] = by_component.get(row.get("component"), 0) + 1
    dead = db.query(LOG_DEAD_LETTERS)
    return {
        "events_24h": len(recent),
        "bytes_24h": bytes_24h,
        "gb_per_day_estimate": round(bytes_24h / 1e9, 6),
        "by_severity": by_severity,
        "by_component": by_component,
        "counters": counters(),
        "queue_depths": queue_depths(),
        "dead_letters": len(dead),
        "sinks": [public_sink(s) for s in sinks],
        "alerts": evaluate_alerts(db, sinks),
        "env_sinks_active": cfg["env_sinks_active"],
        "env_override_warning": (
            "AGENTOS_LOG_SINKS is set, env sinks win over Settings sinks."
            if cfg["env_sinks_active"] else None
        ),
        "capture": cfg["capture"],
        "retention_days": cfg["retention_days"],
        "capabilities": {"local": CAPABILITIES["local"], "tail_mode": "polling"},
    }


def export_events(events, fmt):
    if fmt == "csv":
        buffer = io.StringIO()
        fields = ["occurred_at", "severity", "component", "event_type",
                  "workspace_id", "run_id", "agent_id", "message"]
        writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for event in events:
            writer.writerow({k: event.get(k) for k in fields})
        return buffer.getvalue().encode(), "text/csv"
    return _jsonl(events), "application/x-ndjson"
