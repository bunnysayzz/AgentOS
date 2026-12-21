"""Logs management: redaction, isolation, delivery, adapters, caps."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from app.core.collections import LOG_DEAD_LETTERS, LOG_EVENTS, WORKSPACES
from app.core.db import stamp
from app.services import log_service


@pytest.fixture(autouse=True)
def clean_log_state(monkeypatch):
    log_service.reset_state()
    monkeypatch.setattr(log_service, "transport", None)
    monkeypatch.setattr(log_service, "sleep_fn", lambda _s: None)
    for name in ("AGENTOS_LOG_SINKS", "AGENTOS_LOG_CAPTURE"):
        monkeypatch.delenv(name, raising=False)
    yield
    log_service.reset_state()


def _sink(db, **overrides):
    payload = {"name": "hook", "type": "webhook", "enabled": True, "level": "debug",
               "config": {"endpoint": "https://hooks.example.com/logs"}}
    payload.update(overrides)
    sink = log_service.create_sink(db, payload)
    log_service.reset_state()  # drop the sink-created audit copy from queues
    return sink


def _stored_sink(db, sink_id):
    return [s for s in log_service.list_sinks(db) if s["id"] == sink_id][0]


# ─── Redaction and capture ────────────────────────────────────────────


def test_redaction_corpus():
    samples = [
        "key sk-1234567890abcdefghij end",
        "Authorization: Bearer abcdefghijklmnopqrstuvwxyz",
        "cookie: session=abcdef123456",
        "password=hunter2secret",
        "totp=123456",
        "jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.signaturepart",
        "https://bucket.test/file?X-Amz-Signature=deadbeefcafe&ok=1",
        "aws AKIAIOSFODNN7EXAMPLE here",
        "gh ghp_1234567890abcdefghijklmnopqrstuv",
    ]
    for sample in samples:
        out = log_service.redact_text(sample)
        for secret in ("sk-1234", "abcdefghijklmnopqrstuvwxyz", "hunter2secret",
                       "deadbeefcafe", "AKIAIOSFODNN7EXAMPLE", "ghp_1234",
                       "eyJhbGciOiJIUzI1NiJ9"):
            assert secret not in out, sample
    structured = log_service.redact_value(
        {"api_key": "x", "nested": {"password": "y"}, "safe": "keep"})
    assert structured["api_key"] == "[redacted]"
    assert structured["nested"]["password"] == "[redacted]"
    assert structured["safe"] == "keep"


def test_guest_forced_metadata_capture():
    event = log_service.build_event(
        "agent.run.started", message="run", guest=True, capture="full",
        body="the prompt", attributes={"prompt": "secret prompt", "mode": "sync"})
    assert event["capture_level"] == "none"
    assert event["body"] is None
    assert "prompt" not in event["attributes"]
    assert event["attributes"]["mode"] == "sync"


def test_attributes_capped_and_truncated():
    attrs = {f"k{i}": "x" * 5000 for i in range(60)}
    event = log_service.build_event("app.test", attributes=attrs)
    assert len(event["attributes"]) <= log_service.MAX_ATTRIBUTES
    assert event["truncated"] is True
    assert all(len(str(v)) <= log_service.MAX_ATTR_VALUE_CHARS + 20
               for v in event["attributes"].values())


# ─── Isolation ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_forged_workspace_filtered(db_session):
    log_service.emit(db_session, "app.test", workspace_id="ws-a", message="alpha")
    log_service.emit(db_session, "app.test", workspace_id="ws-b", message="beta")
    result = log_service.query_events(
        db_session, allowed_workspaces={"ws-a"},
        filters={"workspace_id": "ws-b"})
    assert result["events"] == []
    own = log_service.query_events(db_session, allowed_workspaces={"ws-a"})
    assert [e["message"] for e in own["events"]] == ["alpha"]


@pytest.mark.asyncio
async def test_guest_reads_only_demo_workspace(client, db_session):
    db_session.add(WORKSPACES, stamp(
        {"name": "Demo", "slug": "demo-workspace", "is_demo": True, "owner_id": "x"}))
    demo_id = db_session.query(WORKSPACES, "is_demo", True)[0]["id"]
    log_service.emit(db_session, "app.test", workspace_id=demo_id,
                     message="demo event", guest=True)
    log_service.emit(db_session, "app.test", workspace_id="private-ws",
                     message="private event")
    resp = await client.get("/api/v1/logs")
    assert resp.status_code == 200
    messages = [e["message"] for e in resp.json()["events"]]
    assert "demo event" in messages
    assert "private event" not in messages
    forged = await client.get("/api/v1/logs", params={"workspace_id": "private-ws"})
    assert forged.json()["events"] == []


# ─── Queue, delivery, dead letters ────────────────────────────────────


@pytest.mark.asyncio
async def test_queue_drop_counter(db_session, monkeypatch):
    monkeypatch.setenv("AGENTOS_LOG_QUEUE_SIZE", "2")
    sink = _sink(db_session)
    for i in range(4):
        log_service.emit(db_session, "app.test", message=f"m{i}", workspace_id="ws")
    assert log_service.counters()[sink["id"]]["dropped"] == 2
    assert log_service.queue_depths()[sink["id"]] == 2


@pytest.mark.asyncio
async def test_sink_down_never_blocks_emit_and_deadletters(db_session, monkeypatch):
    sink = _sink(db_session)

    def boom(*_args):
        raise ConnectionError("sink down")

    monkeypatch.setattr(log_service, "transport", boom)
    event = log_service.emit(db_session, "agent.run.completed",
                             message="run done", workspace_id="ws")
    assert event is not None
    report = log_service.flush_sink(db_session, _stored_sink(db_session, sink["id"]),
                                    max_retries=2)
    assert report["dead"] == 1
    dead = db_session.query(LOG_DEAD_LETTERS)
    assert len(dead) == 1
    assert "sink down" in dead[0]["reason"]
    assert log_service.counters()[sink["id"]]["dead"] == 1


@pytest.mark.asyncio
async def test_deadletter_replay(db_session, monkeypatch):
    sink = _sink(db_session)
    monkeypatch.setattr(log_service, "transport", lambda *a: 500)
    log_service.emit(db_session, "app.test", message="retry me", workspace_id="ws")
    log_service.flush_sink(db_session, _stored_sink(db_session, sink["id"]), max_retries=1)
    assert len(db_session.query(LOG_DEAD_LETTERS)) == 1
    seen = []
    monkeypatch.setattr(log_service, "transport",
                        lambda m, u, h, b: seen.append(b) or 200)
    result = log_service.replay_dead_letters(db_session, sink["id"])
    assert result["replayed"] == 1
    assert result["delivered"] == 1
    assert db_session.query(LOG_DEAD_LETTERS) == []
    assert b"retry me" in seen[0]


@pytest.mark.asyncio
async def test_sampling_never_audit_error_approval_budget(db_session):
    sink = _sink(db_session, sampling_rate=0.0)
    stored = _stored_sink(db_session, sink["id"])
    cases = [
        log_service.build_event("app.noise", severity="debug"),
        log_service.build_event("audit.login", plane="audit"),
        log_service.build_event("app.boom", severity="error"),
        log_service.build_event("approval.decided"),
        log_service.build_event("budget.reserved"),
    ]
    sampled = [log_service.should_sample_out(e, stored) for e in cases]
    assert sampled == [True, False, False, False, False]


@pytest.mark.asyncio
async def test_daily_byte_cap_rejects(db_session, monkeypatch):
    sink = _sink(db_session, daily_byte_cap=10)
    called = []
    monkeypatch.setattr(log_service, "transport",
                        lambda *a: called.append(a) or 200)
    log_service.emit(db_session, "app.test", message="x" * 200, workspace_id="ws")
    report = log_service.flush_sink(db_session, _stored_sink(db_session, sink["id"]))
    assert report["rejected"] == 1
    assert called == []
    assert log_service.counters()[sink["id"]]["rejected"] == 1


# ─── Adapters ─────────────────────────────────────────────────────────


def _event(**kw):
    return log_service.build_event(
        "agent.run.completed", message="done", workspace_id="ws-1",
        run_id="run-1", agent_id="agent-1", component="runs", **kw)


def test_adapter_payload_shapes():
    event = _event()

    method, url, headers, body = log_service.build_request(
        {"type": "loki", "config": {"endpoint": "https://loki.example.com", "tenant": "ws-1"}},
        [event], None)
    payload = json.loads(body)
    labels = payload["streams"][0]["stream"]
    assert set(labels) == {"service", "component", "level", "env"}
    assert "ws-1" not in labels.values()
    assert headers["X-Scope-OrgID"] == "ws-1"
    assert payload["streams"][0]["values"][0][2]["workspace_id"] == "ws-1"

    _m, url, _h, body = log_service.build_request(
        {"type": "otlp", "config": {"endpoint": "https://otel.example.com"}}, [event], "tok")
    assert url.endswith("/v1/logs")
    record = json.loads(body)["resourceLogs"][0]["scopeLogs"][0]["logRecords"][0]
    assert record["severityText"] == "INFO"

    _m, url, headers, body = log_service.build_request(
        {"type": "clickhouse", "config": {"endpoint": "https://ch.example.com",
                                          "database": "agentos", "table": "logs"}},
        [event], "user:pass")
    assert "INSERT" in url and "JSONEachRow" in url
    assert headers["X-ClickHouse-User"] == "user"
    assert json.loads(body.decode().strip())["event_id"] == event["event_id"]

    _m, url, _h, body = log_service.build_request(
        {"type": "opensearch", "config": {"endpoint": "https://os.example.com", "index": "logs"}},
        [event], "user:pass")
    lines = body.decode().strip().split("\n")
    assert json.loads(lines[0])["index"]["_index"] == "logs"
    assert json.loads(lines[1])["@timestamp"] == event["occurred_at"]

    _m, url, headers, body = log_service.build_request(
        {"type": "gcp_logging", "config": {"project": "demo-proj"}}, [event], "tok")
    entry = json.loads(body)["entries"][0]
    assert entry["logName"] == "projects/demo-proj/logs/agentos"
    assert headers["Authorization"] == "Bearer tok"

    _m, url, _h, body = log_service.build_request(
        {"type": "gcp_bigquery", "config": {"project": "p", "dataset": "d", "table": "t"}},
        [event], "tok")
    assert "insertAll" in url
    assert json.loads(body)["rows"][0]["insertId"] == event["event_id"]

    _m, url, _h, body = log_service.build_request(
        {"type": "azure_logs", "config": {"dce_endpoint": "https://dce.example.com",
                                          "dcr_id": "dcr-1", "stream": "Custom-Logs"}},
        [event], "tok")
    assert "dataCollectionRules/dcr-1/streams/Custom-Logs" in url
    assert json.loads(body)[0]["TimeGenerated"] == event["occurred_at"]

    _m, url, _h, _b = log_service.build_request(
        {"type": "azure_adx", "config": {"cluster": "mycluster", "database": "db", "table": "Logs"}},
        [event], "tok")
    assert "mycluster.kusto.windows.net/v1/rest/ingest/db/Logs" in url

    _m, url, headers, body = log_service.build_request(
        {"type": "aws_cloudwatch", "config": {"log_group": "/agentos", "region": "eu-west-1"}},
        [event], "AKIDEXAMPLE:secretkey")
    assert headers["X-Amz-Target"] == "Logs_20140328.PutLogEvents"
    assert headers["Authorization"].startswith("AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/")
    assert "Signature=" in headers["Authorization"]
    assert json.loads(body)["logGroupName"] == "/agentos"

    method, url, headers, body = log_service.build_request(
        {"type": "s3", "config": {"bucket": "logs-bucket", "region": "us-east-1"}},
        [event], "AKIDEXAMPLE:secretkey")
    assert method == "PUT"
    assert "/logs-bucket/agentos-logs/" in url and url.endswith(".jsonl")
    assert "Signature=" in headers["Authorization"]


def test_stdout_and_file_sinks(db_session, tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTOS_LOG_SPOOL_PATH", str(tmp_path))
    written = []
    monkeypatch.setattr(log_service, "stdout_writer", written.append)
    out_sink = log_service.create_sink(db_session, {"name": "out", "type": "stdout", "level": "debug"})
    file_sink = log_service.create_sink(
        db_session, {"name": "file", "type": "file", "level": "debug",
                     "config": {"filename": "agentos.log", "max_bytes": 200}})
    log_service.reset_state()
    log_service.emit(db_session, "app.test", message="hello logs", workspace_id="ws")
    for sink in (out_sink, file_sink):
        report = log_service.flush_sink(db_session, _stored_sink(db_session, sink["id"]))
        assert report["delivered"] == 1
    assert "hello logs" in written[0]
    assert "hello logs" in (tmp_path / "agentos.log").read_text()


# ─── Config, secrets, env, retention ──────────────────────────────────


@pytest.mark.asyncio
async def test_secret_never_returned(db_session):
    sink = _sink(db_session, secret="super-secret-value")
    assert "super-secret-value" not in json.dumps(sink)
    assert sink["has_secret"] is True
    listed = [log_service.public_sink(s) for s in log_service.list_sinks(db_session)]
    assert "super-secret-value" not in json.dumps(listed)
    assert "secret_encrypted" not in json.dumps(listed)


@pytest.mark.asyncio
async def test_env_sinks_win_over_settings(db_session, monkeypatch):
    _sink(db_session)
    monkeypatch.setenv("AGENTOS_LOG_SINKS", json.dumps(
        [{"name": "envhook", "type": "webhook",
          "config": {"endpoint": "https://hooks.example.com/env"}}]))
    sinks = log_service.list_sinks(db_session)
    assert [s["name"] for s in sinks] == ["envhook"]
    assert sinks[0]["source"] == "env"
    stats = log_service.stats(db_session, allowed_workspaces=set(), include_system=True)
    assert stats["env_sinks_active"] is True
    assert stats["env_override_warning"]


@pytest.mark.asyncio
async def test_retention_prune(db_session):
    old = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat().replace("+00:00", "Z")
    row = stamp(dict(_event()))
    row["id"] = row["event_id"]
    row["occurred_at"] = old
    db_session.add(LOG_EVENTS, row)
    log_service.emit(db_session, "app.test", message="fresh", workspace_id="ws")
    result = log_service.prune(db_session, retention_days=30)
    assert result["deleted"] == 1
    remaining = db_session.query(LOG_EVENTS)
    assert [r["message"] for r in remaining] == ["fresh"]


@pytest.mark.asyncio
async def test_sink_config_audited_and_audit_copy_emitted(db_session):
    from app.core.collections import AUDIT

    sink = _sink(db_session)
    actions = [r["action"] for r in db_session.query(AUDIT)]
    assert "logs.sink.created" in actions
    copies = [r for r in db_session.query(LOG_EVENTS) if r.get("plane") == "audit"]
    assert copies and copies[0]["event_type"] == "audit.logs.sink.created"
    assert sink["id"]


@pytest.mark.asyncio
async def test_stats_alerts_and_estimate(db_session, monkeypatch):
    sink = _sink(db_session)
    monkeypatch.setattr(log_service, "transport", lambda *a: 500)
    for i in range(12):
        log_service.emit(db_session, "app.boom", severity="error",
                         message=f"boom {i}", workspace_id="ws")
    log_service.flush_sink(db_session, _stored_sink(db_session, sink["id"]), max_retries=1)
    stats = log_service.stats(db_session, allowed_workspaces={"ws"})
    assert stats["events_24h"] >= 12
    assert stats["gb_per_day_estimate"] > 0
    rules = {a["rule"] for a in stats["alerts"]}
    assert "error_rate" in rules
    assert "sink_down" in rules or "dropped_logs" in rules
    assert stats["dead_letters"] >= 1
