import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { PlusIcon, ScrollTextIcon, TrashIcon } from '@/components/Icons'
import {
  createLogSink, deleteLogSink, fetchLogSinks, replayDeadLetters,
  testLogSink, updateLogSink, type LogSink,
} from '@/api/logs'
import { keys } from '@/api/keys'

// Guided fields per sink type. Only these config keys are sent, secrets
// go in the write-only secret field and are never shown again.
const SINK_FIELDS: Record<string, { label: string; fields: [string, string][]; checklist: string }> = {
  stdout: { label: 'Stdout JSON', fields: [], checklist: 'Nothing to provision. Your platform log collector picks it up.' },
  file: { label: 'Rotating file', fields: [['filename', 'File name inside the spool dir']], checklist: 'Set AGENTOS_LOG_SPOOL_PATH to a writable dir. Files rotate by size.' },
  webhook: { label: 'Webhook', fields: [['endpoint', 'https://example.com/logs']], checklist: 'Receiver gets {events: [...]}. Secret signs the body with HMAC SHA256.' },
  otlp: { label: 'OTLP HTTP (Collector, Langfuse, Phoenix, SigNoz)', fields: [['endpoint', 'https://collector.example.com']], checklist: 'Point at an OpenTelemetry Collector or any OTLP logs endpoint. Secret is sent as a bearer token.' },
  s3: { label: 'S3-compatible archive', fields: [['bucket', 'Bucket'], ['region', 'Region'], ['endpoint', 'Endpoint (blank for AWS S3)'], ['prefix', 'Key prefix']], checklist: 'Create a bucket, grant PutObject on the prefix only. Secret format access_key:secret_key. JSONL objects land hourly.' },
  loki: { label: 'Grafana Loki', fields: [['endpoint', 'https://loki.example.com'], ['tenant', 'Tenant id (server set header)']], checklist: 'Run Loki as a separate unmodified container, enable compactor retention on day one, never expose Loki directly. Labels stay service, component, level, env.' },
  clickhouse: { label: 'ClickHouse', fields: [['endpoint', 'https://clickhouse.example.com:8443'], ['database', 'Database'], ['table', 'Table']], checklist: 'Create the table with workspace_id first in the sort key and a TTL. Secret format user:password. Tail is polling, ClickHouse has no native tail here.' },
  opensearch: { label: 'OpenSearch', fields: [['endpoint', 'https://opensearch.example.com:9200'], ['index', 'Index']], checklist: 'Create an index template with dynamic mapping off and an ISM retention policy. Secret format user:password or a bearer token.' },
  gcp_logging: { label: 'GCP Cloud Logging', fields: [['project', 'GCP project id'], ['log_name', 'Log name']], checklist: 'Grant roles/logging.logWriter to the identity. Ambient token via AGENTOS_LOG_GCP_TOKEN, or paste a bearer token as the secret. Set bucket retention, watch duplicate copies.' },
  gcp_bigquery: { label: 'GCP BigQuery', fields: [['project', 'GCP project id'], ['dataset', 'Dataset'], ['table', 'Table']], checklist: 'Create the dataset and table, grant dataEditor on the dataset only. Set a query bytes cap on analysis jobs.' },
  azure_logs: { label: 'Azure Log Analytics', fields: [['dce_endpoint', 'Data collection endpoint'], ['dcr_id', 'Data collection rule id'], ['stream', 'Stream name']], checklist: 'Create a custom table, DCR and stream, grant Monitoring Metrics Publisher. Ambient token via AGENTOS_LOG_AZURE_TOKEN. A daily cap drops data and alerts, set it with care.' },
  azure_adx: { label: 'Azure Data Explorer (ADX)', fields: [['cluster', 'Cluster name'], ['database', 'Database'], ['table', 'Table']], checklist: 'Create the table with a JSON ingestion mapping, grant ingestor on the database. Best for large steady volume or an existing cluster.' },
  aws_cloudwatch: { label: 'AWS CloudWatch Logs', fields: [['log_group', 'Log group'], ['log_stream', 'Log stream'], ['region', 'Region']], checklist: 'Create the log group and set retention, never-expire is a cost trap. Grant logs:PutLogEvents on that group only. Secret format access_key:secret_key, or ambient AWS keys in env.' },
  aws_s3_athena: { label: 'AWS S3 plus Athena archive', fields: [['bucket', 'Bucket'], ['region', 'Region'], ['prefix', 'Key prefix']], checklist: 'JSONL lands partitioned by day for Athena. Create the Athena table over the prefix and set a workgroup bytes-scanned cap.' },
}

export default function LogsTab() {
  const qc = useQueryClient()
  const [type, setType] = useState('otlp')
  const [name, setName] = useState('')
  const [level, setLevel] = useState('info')
  const [sampling, setSampling] = useState('1')
  const [retention, setRetention] = useState('30')
  const [byteCap, setByteCap] = useState('0')
  const [secret, setSecret] = useState('')
  const [config, setConfig] = useState<Record<string, string>>({})
  const [message, setMessage] = useState('')

  const { data, isLoading } = useQuery({ queryKey: keys.logSinks, queryFn: fetchLogSinks })
  const invalidate = () => {
    void qc.invalidateQueries({ queryKey: keys.logSinks })
    void qc.invalidateQueries({ queryKey: keys.logStats })
  }

  const create = useMutation({
    mutationFn: () => createLogSink({
      name: name || SINK_FIELDS[type].label,
      type,
      enabled: true,
      level,
      sampling_rate: Number(sampling),
      retention_days: Number(retention),
      daily_byte_cap: Number(byteCap),
      config,
      secret: secret || undefined,
    }),
    onSuccess: () => {
      setSecret('')
      setConfig({})
      setName('')
      setMessage('Sink saved. Run Test to send a synthetic event.')
      invalidate()
    },
    onError: () => setMessage('Could not save the sink. Check the fields and try again.'),
  })

  const toggle = useMutation({
    mutationFn: (sink: LogSink) => updateLogSink(sink.id, { enabled: !sink.enabled }),
    onSuccess: invalidate,
  })
  const remove = useMutation({ mutationFn: deleteLogSink, onSuccess: invalidate })
  const test = useMutation({
    mutationFn: testLogSink,
    onSuccess: (result) => {
      setMessage(result.ok ? `Test passed. ${result.note}` : `Test failed: ${result.error ?? 'unknown error'}`)
      invalidate()
    },
  })
  const replay = useMutation({
    mutationFn: replayDeadLetters,
    onSuccess: (result) => {
      setMessage(`Replayed ${result.replayed} dead letters, delivered ${result.delivered}.`)
      invalidate()
    },
  })

  const spec = SINK_FIELDS[type]

  return (
    <div className="space-y-6">
      <div className="card p-5 space-y-4">
        <div className="flex items-center gap-2">
          <ScrollTextIcon size={18} />
          <h2 className="font-semibold">Log sinks</h2>
        </div>
        <p className="text-sm text-surface-400">
          Local store is always on. Add external sinks here, owner only. Audit, error,
          approval and budget events are never sampled. Secrets are write-only.
          Native tail exists for local and Loki only, other backends poll.
        </p>
        {data?.env_override_warning && (
          <p className="text-sm text-amber-300">{data.env_override_warning}</p>
        )}
        {message && <p className="text-sm text-surface-300">{message}</p>}

        {isLoading ? (
          <p className="text-sm text-surface-500">Loading sinks...</p>
        ) : (data?.sinks ?? []).length === 0 ? (
          <p className="text-sm text-surface-500">No external sinks yet. Logs stay in the local store.</p>
        ) : (
          <div className="space-y-2">
            {data!.sinks.map((sink) => (
              <div key={sink.id} className="flex flex-wrap items-center gap-2 border border-surface-800 rounded-xl px-3 py-2">
                <div className="min-w-0 flex-1">
                  <p className="text-sm font-medium truncate">{sink.name} <span className="text-surface-500">({sink.type})</span></p>
                  <p className="text-xs text-surface-500">
                    {sink.enabled ? 'enabled' : 'disabled'}, health {sink.health},
                    queue {sink.queue_depth}, delivered {sink.counters.delivered},
                    dropped {sink.counters.dropped}, dead {sink.counters.dead},
                    {' '}{sink.gb_today_estimate} GB today
                    {sink.last_error ? `, last error: ${sink.last_error}` : ''}
                  </p>
                </div>
                <button type="button" className="btn-secondary text-xs"
                  onClick={() => test.mutate(sink.id)} disabled={test.isPending}>Test</button>
                <button type="button" className="btn-secondary text-xs"
                  onClick={() => toggle.mutate(sink)}>{sink.enabled ? 'Disable' : 'Enable'}</button>
                <button type="button" className="btn-secondary text-xs" aria-label={`Delete ${sink.name}`}
                  onClick={() => remove.mutate(sink.id)}><TrashIcon size={14} /></button>
              </div>
            ))}
          </div>
        )}
        <button type="button" className="btn-secondary text-xs"
          onClick={() => replay.mutate()} disabled={replay.isPending}>
          Replay dead letters
        </button>
      </div>

      <div className="card p-5 space-y-4">
        <h3 className="font-semibold">Add a sink</h3>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          <label className="text-sm space-y-1">
            <span className="text-surface-400">Sink type</span>
            <select aria-label="Sink type" className="select-field" value={type}
              onChange={(e) => { setType(e.target.value); setConfig({}) }}>
              {Object.entries(SINK_FIELDS).map(([key, value]) => (
                <option key={key} value={key}>{value.label}</option>
              ))}
            </select>
          </label>
          <label className="text-sm space-y-1">
            <span className="text-surface-400">Name</span>
            <input aria-label="Sink name" className="input-field" value={name}
              onChange={(e) => setName(e.target.value)} placeholder={spec.label} />
          </label>
          {spec.fields.map(([key, label]) => (
            <label key={key} className="text-sm space-y-1">
              <span className="text-surface-400">{label}</span>
              <input aria-label={label} className="input-field" value={config[key] ?? ''}
                onChange={(e) => setConfig((prev) => ({ ...prev, [key]: e.target.value }))} />
            </label>
          ))}
          <label className="text-sm space-y-1">
            <span className="text-surface-400">Secret (write-only, never shown again)</span>
            <input aria-label="Sink secret" type="password" className="input-field" value={secret}
              onChange={(e) => setSecret(e.target.value)} autoComplete="new-password" />
          </label>
          <label className="text-sm space-y-1">
            <span className="text-surface-400">Minimum level</span>
            <select aria-label="Minimum level" className="select-field" value={level}
              onChange={(e) => setLevel(e.target.value)}>
              {['debug', 'info', 'warning', 'error', 'critical'].map((l) => (
                <option key={l} value={l}>{l}</option>
              ))}
            </select>
          </label>
          <label className="text-sm space-y-1">
            <span className="text-surface-400">Sampling rate (0 to 1, verbose events only)</span>
            <input aria-label="Sampling rate" className="input-field" value={sampling}
              onChange={(e) => setSampling(e.target.value)} inputMode="decimal" />
          </label>
          <label className="text-sm space-y-1">
            <span className="text-surface-400">Retention days</span>
            <input aria-label="Retention days" className="input-field" value={retention}
              onChange={(e) => setRetention(e.target.value)} inputMode="numeric" />
          </label>
          <label className="text-sm space-y-1">
            <span className="text-surface-400">Daily byte cap (0 = no cap)</span>
            <input aria-label="Daily byte cap" className="input-field" value={byteCap}
              onChange={(e) => setByteCap(e.target.value)} inputMode="numeric" />
          </label>
        </div>
        <p className="text-xs text-surface-500">{spec.checklist}</p>
        <button type="button" className="btn-primary text-xs"
          onClick={() => create.mutate()} disabled={create.isPending}>
          <PlusIcon size={14} /> Add sink
        </button>
      </div>
    </div>
  )
}
