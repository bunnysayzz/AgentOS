# Logs management

AgentOS keeps one canonical log event model and a local capped store by
default. The owner can fan events out to external sinks from
Settings, Logs tab. No external backend is ever the source of truth for
audit, approvals or budget.

## Two planes

- Audit plane: auth, role and invite changes, approval decisions,
  budget events, sink config changes, export and delete. Written to
  the database first, never sampled, never dropped. A copy rides the
  log pipeline to external sinks.
- Observability plane: app, run, provider, tool and sink events.
  Async and batched. A dead sink never slows or fails a run, loss is
  counted and shown, never silent.

## Canonical event, schema v1

Every event carries schema_version, event_id, event_type, occurred_at,
severity, component, env, app_version, workspace_id (server-derived,
never from a client payload), hashed user id, agent, team,
orchestrator, workflow and run ids, tool, provider, model,
duration_ms, message, attributes, capture_level and plane.
Attributes are capped in count and size, truncation is flagged.

Capture levels: none is metadata only, redacted scrubs bodies, full
keeps bodies. Secrets are scrubbed at every level: provider keys, JWTs,
Authorization and cookie headers, passwords, TOTP codes and signed URL
parameters. Guests are forced to metadata capture and only ever see
the demo workspace.

## Local store and UI

Events land in the log_events collection of your existing database,
capped by AGENTOS_LOG_LOCAL_MAX_EVENTS and pruned by retention
(AGENTOS_LOG_RETENTION_DAYS, errors kept at least 30 days, audit copies
kept). The Logs page tails the local store with a polling cursor every
2 seconds, labelled as polling, with level, component, search, run and
agent filters, counters, sink health and JSONL or CSV export. A
short-lived SSE feed is available at GET /api/v1/logs/tail?stream=true.

## Sinks

Owner or instance admin only, because a sink can send every
workspace's logs to an external account. Secrets are encrypted at rest
and never returned by the API. Each sink has its own level, sampling
rate, retention days and daily byte cap with a GB per day estimate.
Sampling never applies to audit, error, approval or budget events.
Delivery uses a bounded queue per sink, a DB outbox, retry with
backoff, a circuit breaker and a dead-letter collection with replay
from Settings or POST /api/v1/logs/deadletter/replay. Test connection
writes one synthetic event through the real adapter. Write accepted is
not read-back proof, that needs read permission on the backend.

Supported sink types, all real HTTP routes:

- stdout JSON lines, rotating file under AGENTOS_LOG_SPOOL_PATH
- webhook with HMAC signature, OTLP HTTP JSON logs (Collector,
  Langfuse, Phoenix, SigNoz and friends as OTLP receivers)
- S3-compatible JSONL archive, SigV4 signed
- Grafana Loki push. Labels are only service, component, level, env.
  IDs ride as structured metadata. The tenant header is set by the
  server. Run Loki as a separate unmodified container and never expose
  it directly, Loki trusts the tenant header.
- ClickHouse INSERT JSONEachRow, OpenSearch bulk
- GCP Cloud Logging entries.write, BigQuery insertAll
- Azure Log Analytics Logs Ingestion, Azure Data Explorer ingest route
- AWS CloudWatch PutLogEvents with SigV4, S3 archive partitioned by
  day for Athena (create the Athena table over the prefix and set a
  workgroup bytes-scanned cap)

Capability flags are honest: native tail exists for the local store
and Loki only. Everything else is a write route and the UI polls.

## Identity

Ambient identity first where the platform provides it in env:
AGENTOS_LOG_GCP_TOKEN or GOOGLE_OAUTH_ACCESS_TOKEN for GCP,
AGENTOS_LOG_AZURE_TOKEN or AZURE_ACCESS_TOKEN for Azure, and
AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, AWS_SESSION_TOKEN for AWS
and S3. A pasted secret in Settings is the encrypted fallback. Native
cloud SDK OAuth and metadata-server token minting are not bundled, so
on GCP or Azure you supply a token through env or paste one. That is a
stated limit, not a hidden one.

Custom endpoints go through the existing SSRF guard at send time.
Private endpoints need allow_private_endpoint in the sink config,
which only the owner can set.

## Env config, headless

- AGENTOS_LOG_SINKS: JSON list of sink objects. Env sinks win over
  Settings sinks, the UI shows a warning when they are active.
  Per-sink token env: AGENTOS_LOG_SINK_<NAME>_TOKEN.
- AGENTOS_LOG_LEVEL, AGENTOS_LOG_CAPTURE (none, redacted, full)
- AGENTOS_LOG_RETENTION_DAYS, AGENTOS_LOG_QUEUE_SIZE
- AGENTOS_LOG_SPOOL_PATH, AGENTOS_LOG_LOCAL_MAX_EVENTS

Example:

```bash
AGENTOS_LOG_SINKS='[{"name":"collector","type":"otlp","level":"info","config":{"endpoint":"https://collector.example.com"}}]'
```

## Alerts and cost

Stats evaluate built-in rules: error rate spike, sink unhealthy,
dropped or dead-lettered logs, and volume near the daily byte cap. A
firing rule writes one audit event per hour. The daily byte cap is the
seatbelt on clouds with no hard cap. Watch duplicate ingestion, every
copy bills.

## API

- GET /api/v1/logs, search and filter with cursor
- GET /api/v1/logs/tail, polling cursor or SSE with stream=true
- GET /api/v1/logs/stats, counters, cost estimate, alerts
- GET, POST, PATCH, DELETE /api/v1/logs/sinks, owner only
- POST /api/v1/logs/sinks/{id}/test
- POST /api/v1/logs/deadletter/replay
- GET /api/v1/logs/export?format=jsonl or csv
- POST /api/v1/logs/retention/prune, owner only, also runs at startup

Demo deployments ship with external sinks off and metadata capture.
